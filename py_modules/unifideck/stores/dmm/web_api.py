"""FANZA / DMM web API client for Doujin PC games and DLsoft PC games.

Endpoints verified against live FANZA/DMM web interfaces:
- Doujin library: ``GET https://www.dmm.co.jp/dc/doujin/api/mylibraries/``
- Doujin detail:  ``GET https://www.dmm.co.jp/dc/doujin/api/mylibraries/details/{contentId}/``
- DLsoft library: ``GET https://dlsoft.dmm.co.jp/ajax/v1/library`` (requires ``X-CSRF-TOKEN``)
- DLsoft detail:  ``GET https://dlsoft.dmm.co.jp/ajax/v1/library/detail/{single|set}/?productId=...``

Session handling:
DMM separates long-lived ``login_secure_id`` (~1 year) from short-lived
``ec_session`` (~2 hours). XHR endpoints return 401 when ``ec_session``
expires without triggering automatic re-login; fetching the regular library
HTML page after dropping stale session cookies revives ``ec_session``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

from .session import DmmSessionStore
from .web_parse import (
    extract_csrf_token,
    large_dlsoft_package,
    large_doujin_cover,
    parse_jp_date,
    parse_size_text,
    resolve_dlsoft_urls,
    resolve_doujin_urls,
    volume_mb_to_bytes,
)

__all__ = [
    "DmmRegionError",
    "DmmWebApiClient",
    "DmmWebAuthError",
    "DmmWebDownloadPlan",
    "extract_csrf_token",
    "large_dlsoft_package",
    "large_doujin_cover",
    "parse_jp_date",
    "parse_size_text",
    "volume_mb_to_bytes",
]

logger = logging.getLogger(__name__)

DOUJIN_LIBRARY_PAGE = "https://www.dmm.co.jp/dc/-/mylibrary/"
DOUJIN_API_BASE = "https://www.dmm.co.jp/dc/doujin/api"
DLSOFT_LIBRARY_PAGE = "https://dlsoft.dmm.co.jp/library/"
DLSOFT_LIBRARY_API = "https://dlsoft.dmm.co.jp/ajax/v1/library"
DLSOFT_DETAIL_API = "https://dlsoft.dmm.co.jp/ajax/v1/library/detail"

WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)

_LOGIN_URL_RE = re.compile(r"accounts\.dmm\.(?:co\.jp|com)/service/login", re.IGNORECASE)
_REGION_RE = re.compile(r"not available in your region|service/not-available|region", re.IGNORECASE)


class DmmWebAuthError(RuntimeError):
    """Raised when FANZA / DMM rejects the web session as unauthenticated."""


class DmmRegionError(RuntimeError):
    """Raised when FANZA / DMM blocks access due to regional restrictions."""


@dataclass(frozen=True)
class DmmWebDownloadPlan:
    """Resolved download URLs and metadata for a Doujin or DLsoft title."""

    game_id: str
    urls: tuple[str, ...]
    file_type: str = ""
    size_bytes: int | None = None
    has_softdenchi: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _looks_like_login_html(text: str) -> bool:
    head = (text or "")[:1000]
    return head.lstrip().startswith("<") and (
        "service/login" in head or "ログイン" in head
    )


def _check_region_block(url: str, body: str) -> None:
    if "not-available" in url.lower() or (
        body.lstrip().startswith("<") and _REGION_RE.search(body[:1500])
    ):
        raise DmmRegionError(
            "DMM/FANZA restricted access from your region.",
        )


def _is_auth_failure(final_url: str, status: int, body: str) -> bool:
    return bool(
        status == 401
        or _LOGIN_URL_RE.search(final_url)
        or _looks_like_login_html(body)
    )


def _decode_json_object(url: str, status: int, final_url: str, text: str) -> dict[str, Any]:
    _check_region_block(final_url, text)
    if status >= 400:
        raise RuntimeError(f"DMM API returned HTTP {status} for {url}")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"Unexpected non-JSON DMM response from {url}") from exc
    if not isinstance(payload, dict):
        raise TypeError(f"Unexpected DMM JSON payload type from {url}")
    return payload


class DmmWebApiClient:
    """Async HTTP client for FANZA Doujin & DLsoft library and downloads."""

    def __init__(self, session_store: DmmSessionStore) -> None:
        self._sessions = session_store
        self._csrf_token: str = ""
        self._revive_lock = asyncio.Lock()

    def _make_session(
        self,
        override_cookies: list[dict[str, Any]] | None = None,
        *,
        drop_stale: bool = False,
        total_timeout: float = 30.0,
    ) -> aiohttp.ClientSession:
        jar = self._sessions.build_cookie_jar(
            override_cookies, drop_stale=drop_stale,
        )
        connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
        headers = {
            "User-Agent": WEB_USER_AGENT,
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        }
        return aiohttp.ClientSession(
            connector=connector,
            cookie_jar=jar,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=total_timeout),
        )

    async def _fetch_revive_page(self) -> bool:
        async with self._make_session(drop_stale=True) as session:
            async with session.get(
                DOUJIN_LIBRARY_PAGE,
                headers={"Accept": "text/html"},
                allow_redirects=True,
            ) as resp:
                final_url = str(resp.url)
                body = await resp.text(errors="replace")
                if resp.status >= 400 or _LOGIN_URL_RE.search(final_url):
                    return False
                if _looks_like_login_html(body):
                    return False
            self._sessions.update_web_cookies_from_jar(session.cookie_jar)
        return True

    async def revive_session(self) -> bool:
        """Refresh a 2-hour expired ``ec_session`` via ``login_secure_id``."""
        async with self._revive_lock:
            self._csrf_token = ""
            try:
                return await self._fetch_revive_page()
            except Exception as exc:
                logger.debug("[DmmWebApi] session revive failed: %s", exc)
                return False

    async def _http_get_text(
        self,
        url: str,
        *,
        headers: dict[str, str],
        override_cookies: list[dict[str, Any]] | None = None,
        persist_cookies: bool = False,
    ) -> tuple[int, str, str]:
        async with self._make_session(override_cookies) as session:
            async with session.get(url, headers=headers, allow_redirects=True) as resp:
                final_url = str(resp.url)
                text = await resp.text(errors="replace")
                status = resp.status
                if persist_cookies and status == 200 and not _LOGIN_URL_RE.search(final_url):
                    self._sessions.update_web_cookies_from_jar(session.cookie_jar)
        return status, final_url, text

    async def _fetch_json(
        self,
        url: str,
        *,
        referer: str,
        csrf_token: str = "",
        override_cookies: list[dict[str, Any]] | None = None,
        allow_revive: bool = True,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": referer,
        }
        if csrf_token:
            headers["X-CSRF-TOKEN"] = csrf_token
            headers["Content-Type"] = "application/json"

        status, final_url, text = await self._http_get_text(
            url, headers=headers, override_cookies=override_cookies,
        )
        if _is_auth_failure(final_url, status, text):
            if allow_revive and override_cookies is None and await self.revive_session():
                refreshed = await self._get_dlsoft_csrf(force=True) if csrf_token else ""
                return await self._fetch_json(
                    url, referer=referer, csrf_token=refreshed, allow_revive=False,
                )
            raise DmmWebAuthError("DMM/FANZA session expired. Please sign in again.")
        return _decode_json_object(url, status, final_url, text)

    async def _get_dlsoft_csrf(self, *, force: bool = False) -> str:
        if self._csrf_token and not force:
            return self._csrf_token
        status, final_url, body = await self._http_get_text(
            DLSOFT_LIBRARY_PAGE,
            headers={"Accept": "text/html"},
            persist_cookies=True,
        )
        if _is_auth_failure(final_url, status, body):
            if not force and await self.revive_session():
                return await self._get_dlsoft_csrf(force=True)
            raise DmmWebAuthError("DMM/FANZA session expired. Please sign in again.")
        _check_region_block(final_url, body)
        token = extract_csrf_token(body)
        if not token:
            raise RuntimeError("Could not locate DLsoft CSRF token")
        self._csrf_token = token
        return token

    async def validate_session(
        self, override_cookies: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Return True when web cookies pass the Doujin library auth probe."""
        url = (
            f"{DOUJIN_API_BASE}/mylibraries/"
            "?page=1&sort=purchasedate_desc&genre=all&limit=1"
        )
        try:
            data = await self._fetch_json(
                url,
                referer=DOUJIN_LIBRARY_PAGE,
                override_cookies=override_cookies,
                allow_revive=(override_cookies is None),
            )
        except DmmWebAuthError:
            return False
        except Exception as exc:
            logger.debug("[DmmWebApi] validate_session failed: %s", exc)
            return False
        return str(data.get("error_code")) == "0"

    @staticmethod
    def _parse_doujin_entry(
        item: Any, purchased: str | None, seen: set[str],
    ) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        if not item.get("isDownloadGame") or item.get("isUnavailable"):
            return None
        cid = str(item.get("contentId") or item.get("productId") or "").strip()
        if not cid or cid in seen:
            return None
        seen.add(cid)
        return {**item, "_purchased_at": purchased}

    @classmethod
    def _collect_doujin_page(
        cls, groups: Any, seen: set[str], games: list[dict[str, Any]],
    ) -> int:
        if not isinstance(groups, dict):
            return 0
        page_count = 0
        for date_label, items in groups.items():
            purchased = parse_jp_date(date_label)
            for item in items or []:
                if isinstance(item, dict):
                    page_count += 1
                entry = cls._parse_doujin_entry(item, purchased, seen)
                if entry is not None:
                    games.append(entry)
        return page_count

    async def get_doujin_games(self) -> list[dict[str, Any]]:
        """Return all owned downloadable PC games from the FANZA Doujin library."""
        games: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in range(1, 200):
            url = (
                f"{DOUJIN_API_BASE}/mylibraries/"
                f"?page={page}&sort=purchasedate_desc&genre=all&limit=100"
            )
            payload = await self._fetch_json(url, referer=DOUJIN_LIBRARY_PAGE)
            if str(payload.get("error_code")) != "0":
                raise RuntimeError(
                    f"DMM doujin library error_code={payload.get('error_code')}",
                )
            data = payload.get("data") or {}
            page_count = self._collect_doujin_page(data.get("items"), seen, games)
            if page_count == 0 or data.get("hasNext") is not True:
                break
        return games

    async def get_doujin_detail(self, content_id: str) -> dict[str, Any]:
        """Fetch detail metadata + download links for one Doujin item."""
        url = f"{DOUJIN_API_BASE}/mylibraries/details/{content_id}/"
        referer = f"https://www.dmm.co.jp/dc/-/mylibrary/detail/=/product_id={content_id}/"
        payload = await self._fetch_json(url, referer=referer)
        if str(payload.get("error_code")) != "0":
            raise RuntimeError(
                f"DMM doujin detail error_code={payload.get('error_code')}",
            )
        detail = payload.get("data")
        if not isinstance(detail, dict):
            raise TypeError(f"Empty DMM doujin detail for {content_id}")
        return detail

    async def resolve_doujin_download(
        self, game_id: str, content_id: str,
    ) -> DmmWebDownloadPlan:
        """Resolve download URLs and DRM info for a FANZA Doujin game."""
        detail = await self.get_doujin_detail(content_id)
        urls = resolve_doujin_urls(detail.get("downloadLinks"))
        if not urls:
            raise RuntimeError(f"No downloadable files found for {content_id}")
        raw_drm = detail.get("drm")
        drm: dict[str, Any] = raw_drm if isinstance(raw_drm, dict) else {}
        has_softdenchi = bool(drm.get("softDenchi"))
        warnings = ("softdenchi_drm",) if has_softdenchi else ()
        return DmmWebDownloadPlan(
            game_id=game_id,
            urls=tuple(urls),
            size_bytes=parse_size_text(detail.get("fileSize")),
            has_softdenchi=has_softdenchi,
            warnings=warnings,
        )

    async def get_dlsoft_games(self) -> list[dict[str, Any]]:
        """Return all owned PC games from the FANZA DLsoft library (sets expanded)."""
        csrf = await self._get_dlsoft_csrf()
        raw_items: list[dict[str, Any]] = []
        total: int | None = None
        for page in range(1, 200):
            url = (
                f"{DLSOFT_LIBRARY_API}"
                f"?service=all&brand=&searchWord=&sort=order_desc&browserOnly=0&page={page}"
            )
            payload = await self._fetch_json(
                url, referer=DLSOFT_LIBRARY_PAGE, csrf_token=csrf,
            )
            body = payload.get("body") or {}
            items = body.get("library") or []
            if isinstance(body.get("totalCount"), int):
                total = body["totalCount"]
            if not items:
                break
            raw_items.extend(i for i in items if isinstance(i, dict))
            if total is not None and len(raw_items) >= total:
                break

        return await self._expand_dlsoft_sets(raw_items, csrf)

    @staticmethod
    def _split_dlsoft_items(
        raw_items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
        singles: list[dict[str, Any]] = []
        sets: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items:
            pid = str(item.get("productId") or item.get("contentId") or "").strip()
            if not pid:
                continue
            if item.get("libraryProductType") == "set":
                sets.append(item)
            elif pid not in seen:
                seen.add(pid)
                singles.append(item)
        return singles, sets, seen

    async def _expand_dlsoft_sets(
        self, raw_items: list[dict[str, Any]], csrf: str,
    ) -> list[dict[str, Any]]:
        singles, sets, seen = self._split_dlsoft_items(raw_items)
        for parent in sets:
            parent_id = str(parent.get("productId") or parent.get("contentId") or "").strip()
            children = await self._safe_set_children(parent_id, csrf)
            for child in children:
                cid = str(child.get("productId") or child.get("contentId") or "").strip()
                if cid and cid not in seen:
                    seen.add(cid)
                    singles.append(child)
        return singles

    async def _safe_set_children(
        self, parent_id: str, csrf: str,
    ) -> list[dict[str, Any]]:
        try:
            return await self._fetch_dlsoft_set_children(parent_id, csrf)
        except DmmWebAuthError:
            raise
        except Exception as exc:
            logger.debug("[DmmWebApi] set expand failed for %s: %s", parent_id, exc)
            return []

    async def _fetch_dlsoft_set_children(
        self, parent_id: str, csrf: str,
    ) -> list[dict[str, Any]]:
        url = f"{DLSOFT_DETAIL_API}/set/?productId={parent_id}"
        referer = f"https://dlsoft.dmm.co.jp/library/detail/set/{parent_id}/"
        payload = await self._fetch_json(url, referer=referer, csrf_token=csrf)
        body = payload.get("body") or {}
        order_date = (body.get("order") or {}).get("orderDate")
        out: list[dict[str, Any]] = []
        for entry in body.get("childProducts") or []:
            if not isinstance(entry, dict):
                continue
            product = entry.get("product")
            if not isinstance(product, dict):
                continue
            raw_dl = entry.get("download")
            dl: dict[str, Any] = raw_dl if isinstance(raw_dl, dict) else {}
            if dl.get("canDownload") is False:
                continue
            out.append({
                **product,
                "_parent_product_id": parent_id,
                "_order_date": order_date,
                "_volume": dl.get("volume"),
            })
        return out

    async def get_dlsoft_detail(
        self,
        product_id: str,
        *,
        parent_product_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch DLsoft download details for a standalone item or set child."""
        csrf = await self._get_dlsoft_csrf()
        if parent_product_id:
            url = f"{DLSOFT_DETAIL_API}/set/?productId={parent_product_id}"
            referer = f"https://dlsoft.dmm.co.jp/library/detail/set/{parent_product_id}/"
            payload = await self._fetch_json(url, referer=referer, csrf_token=csrf)
            body = payload.get("body") or {}
            for entry in body.get("childProducts") or []:
                if not isinstance(entry, dict):
                    continue
                prod = entry.get("product")
                if isinstance(prod, dict) and str(prod.get("productId") or "") == product_id:
                    return entry
            raise RuntimeError(f"Set child {product_id} not found in {parent_product_id}")

        url = f"{DLSOFT_DETAIL_API}/single/?productId={product_id}"
        referer = f"https://dlsoft.dmm.co.jp/library/detail/single/{product_id}/"
        payload = await self._fetch_json(url, referer=referer, csrf_token=csrf)
        detail = (payload.get("body") or {}).get("productDetail")
        if not isinstance(detail, dict):
            raise TypeError(f"Empty DLsoft detail for {product_id}")
        return detail

    async def resolve_dlsoft_download(
        self,
        game_id: str,
        product_id: str,
        *,
        parent_product_id: str | None = None,
    ) -> DmmWebDownloadPlan:
        """Resolve single or split download URLs for a DLsoft PC game."""
        detail = await self.get_dlsoft_detail(
            product_id, parent_product_id=parent_product_id,
        )
        dl = detail.get("download") if isinstance(detail.get("download"), dict) else None
        if not dl or dl.get("canDownload") is False:
            raise RuntimeError(f"DLsoft title {product_id} is not downloadable")
        urls = resolve_dlsoft_urls(dl)
        if not urls:
            raise RuntimeError(f"No download URLs returned for DLsoft {product_id}")
        return DmmWebDownloadPlan(
            game_id=game_id,
            urls=tuple(urls),
            file_type=str(dl.get("fileType") or ""),
            size_bytes=volume_mb_to_bytes(dl.get("volume")),
        )

    def create_download_session(self) -> aiohttp.ClientSession:
        """Create an authenticated web ``ClientSession`` with no total timeout."""
        return self._make_session(total_timeout=0.0)
