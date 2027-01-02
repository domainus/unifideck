"""DLsite Play v4 / Download v3 async API client and cookie session store.

Uses the Play web API endpoints verified against live DLsite accounts:
- ``GET  https://play.dlsite.com/api/authorize`` — session identity check
- ``GET  https://play.dlsite.com/api/v4/content/count?last=0`` — counts + batch limit
- ``GET  https://play.dlsite.com/api/v4/content/sales?last=0`` — owned worknos
- ``POST https://play.dlsite.com/api/v4/content/works`` — batch metadata (``{"worknos": [...]}``)
- ``GET  https://play.dlsite.com/api/v3/download?workno=...`` — redirect to direct/split/serial
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
from yarl import URL

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

from . import ardia

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://play.dlsite.com/api/authorize"
CONTENT_COUNT_URL = "https://play.dlsite.com/api/v4/content/count"
CONTENT_SALES_URL = "https://play.dlsite.com/api/v4/content/sales"
CONTENT_WORKS_URL = "https://play.dlsite.com/api/v4/content/works"
DOWNLOAD_URL = "https://play.dlsite.com/api/v3/download"
SERIAL_PAGE_TEMPLATE = "https://www.dlsite.com/home/serial/=/product_id/{work_id}.html"

DEFAULT_SESSION_FILE = "~/.local/share/unifideck/dlsite_session.json"
DEFAULT_BATCH_LIMIT = 50
MAX_DOWNLOAD_REDIRECTS = 8
USER_AGENT = "Unifideck/1.0 (DLsite)"

_ALLOWED_COOKIE_DOMAINS = frozenset({
    "dlsite.com",
    "www.dlsite.com",
    "play.dlsite.com",
    "login.dlsite.com",
})

# Official DLsite playable game work types (excludes ASMR/audio, manga, CG,
# video, music, novels, and asset materials).
GAME_WORK_TYPES = frozenset({
    "ACN",  # Action
    "ADV",  # Adventure
    "DNV",  # Digital Novel / Visual Novel
    "ETC",  # Miscellaneous Game
    "PZL",  # Puzzle
    "QIZ",  # Quiz
    "RPG",  # Role Playing
    "SLN",  # Simulation
    "STG",  # Shooting
    "TBL",  # Table
    "TYP",  # Typing
})

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_SPLIT_PART_RE = re.compile(r"/number/(\d+)/", re.IGNORECASE)
_SERIAL_ROW_RE = re.compile(
    r"<tr[^>]*>\s*<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>\s*</tr>", re.IGNORECASE | re.DOTALL)
_SERIAL_HEADING_RE = re.compile(
    r"<h2[^>]*>\s*(?:シリアル番号|ライセンスキー)\s*</h2>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_STATIC_ASSET_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".css", ".js")


class DlsiteAuthError(RuntimeError):
    """Raised when DLsite rejects the session as unauthorized."""


@dataclass(frozen=True)
class DlsiteSerialNumber:
    """One serial/license key scraped from a serial-required work page."""

    label: str
    value: str


@dataclass(frozen=True)
class DlsiteDownloadPlan:
    """Normalized download plan for direct, split-part, or serial works."""

    work_id: str
    urls: tuple[str, ...]
    serial_numbers: tuple[DlsiteSerialNumber, ...] = field(default_factory=tuple)


def normalize_dlsite_url(url: str | None) -> str:
    """Resolve scheme-relative DLsite CDN URLs (``//img.dlsite.jp/...``)."""
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    return cleaned


def pick_work_title(name_field: Any, fallback: str) -> str:
    """Select the best localized title from a DLsite v4 ``name`` object."""
    if isinstance(name_field, str) and name_field.strip():
        return name_field.strip()
    if isinstance(name_field, dict):
        for lang in ("en_US", "ja_JP", "zh_TW", "zh_CN", "ko_KR"):
            val = name_field.get(lang)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in name_field.values():
            if isinstance(val, str) and val.strip():
                return val.strip()
    return fallback


def filter_cdp_cookies(raw_cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only persistent DLsite auth cookies, stripping Cloudflare noise."""
    kept: list[dict[str, Any]] = []
    for cookie in raw_cookies:
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "")
        domain = str(cookie.get("domain") or "").strip().lstrip(".").lower()
        if not name or domain not in _ALLOWED_COOKIE_DOMAINS:
            continue
        if name.startswith(("cf_", "__cf")):
            continue
        kept.append({
            "name": name,
            "value": value,
            "domain": str(cookie.get("domain") or domain),
            "path": str(cookie.get("path") or "/"),
            "secure": bool(cookie.get("secure", True)),
            "httpOnly": bool(cookie.get("httpOnly", False)),
            "expires": cookie.get("expires"),
        })
    return kept


def classify_download_redirect(location: str) -> str:
    """Classify a ``/api/v3/download`` redirect location."""
    parsed = urlparse(location)
    path = parsed.path.lower()
    if "restricted-access-notice" in path:
        return "restricted"
    if "/login" in path or "/signin" in path:
        return "login"
    if "/home/download/split" in path or "/home/split" in path:
        return "split"
    if "/home/serial" in path or "/home/download/serial" in path:
        return "serial"
    if "/home/download" in path or "/modpub/" in path:
        return "direct"
    return "unknown"


def parse_split_download_urls(page_url: str, body: str) -> list[str]:
    """Extract numbered split-archive download URLs sorted by part number."""
    numbered: dict[int, str] = {}
    for match in _HREF_RE.finditer(body):
        href = html.unescape(match.group(1).strip())
        resolved = urljoin(page_url, href)
        part_match = _SPLIT_PART_RE.search(resolved)
        if not part_match or "/home/download/" not in resolved:
            continue
        part_num = int(part_match.group(1))
        numbered.setdefault(part_num, resolved)
    return [numbered[num] for num in sorted(numbered)]


def parse_serial_download_url(page_url: str, body: str) -> str | None:
    """Extract the download button from a DLsite page, skipping ``/modpub`` icons."""
    fallback: str | None = None
    for match in _HREF_RE.finditer(body):
        href = html.unescape(match.group(1).strip())
        resolved = urljoin(page_url, href)
        if classify_download_redirect(resolved) != "direct":
            continue
        path = urlparse(resolved).path.lower()
        if path.startswith("/home/download"):
            return resolved
        if fallback is None and not path.endswith(_STATIC_ASSET_SUFFIXES):
            fallback = resolved
    return fallback


def parse_serial_numbers(body: str) -> list[DlsiteSerialNumber]:
    """Extract serial or PlayDRM license-key rows from a DLsite page."""
    heading = _SERIAL_HEADING_RE.search(body)
    if heading is None:
        return []
    section = body[heading.end() : heading.end() + 8192]
    results: list[DlsiteSerialNumber] = []
    for row in _SERIAL_ROW_RE.finditer(section):
        label = html.unescape(_HTML_TAG_RE.sub("", row.group(1))).strip()
        value = html.unescape(_HTML_TAG_RE.sub("", row.group(2))).strip()
        if value:
            results.append(DlsiteSerialNumber(label=label or "Serial", value=value))
    return results


def parse_customer_id(payload: Any) -> str | None:
    """Extract a non-empty customer_id from ``/api/authorize`` JSON."""
    if not isinstance(payload, dict) or not payload:
        return None
    raw = payload.get("customer_id")
    if isinstance(raw, int) and raw > 0:
        return str(raw)
    if isinstance(raw, str) and raw.strip() and raw.strip() != "0":
        return raw.strip()
    return None


class DlsiteSessionStore:
    """Persists DLsite session cookies on disk with mode 0600."""

    def __init__(self, session_file: str = DEFAULT_SESSION_FILE) -> None:
        self._path = Path(session_file).expanduser()
        self._data: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = loaded
        except Exception as exc:
            logger.warning("[DlsiteSession] Could not read session file: %s", exc)
            self._data = {}

    def save(self, cookies: list[dict[str, Any]], customer_id: str) -> None:
        """Persist filtered cookies and customer_id, owner-readable only."""
        self._persist({"customer_id": customer_id, "cookies": filter_cdp_cookies(cookies)})

    def use_ardia(self, customer_id: str) -> None:
        self._persist({"customer_id": customer_id, "browser": "ardia"})

    @property
    def uses_ardia(self) -> bool:
        return self._data.get("browser") == "ardia" and bool(self.customer_id)

    def _persist(self, data: dict[str, Any]) -> None:
        self._data = data
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._data, indent=2), encoding="utf-8",
            )
            self._path.chmod(0o600)
        except Exception:
            logger.exception("[DlsiteSession] Could not save session file")

    def clear(self) -> None:
        """Delete the saved session file and clear in-memory state."""
        self._data = {}
        try:
            if self._path.exists():
                self._path.unlink()
        except Exception as exc:
            logger.warning("[DlsiteSession] Could not remove session file: %s", exc)

    @property
    def cookies(self) -> list[dict[str, Any]]:
        raw = self._data.get("cookies")
        return list(raw) if isinstance(raw, list) else []

    @property
    def customer_id(self) -> str:
        return str(self._data.get("customer_id") or "")

    def has_session(self) -> bool:
        return self.uses_ardia or bool(self.cookies)

    def build_cookie_jar(
        self, override_cookies: list[dict[str, Any]] | None = None,
    ) -> aiohttp.CookieJar:
        """Populate an ``aiohttp.CookieJar`` for ``dlsite.com`` requests."""
        jar = aiohttp.CookieJar()
        items = override_cookies if override_cookies is not None else self.cookies
        for item in items:
            name = str(item.get("name") or "")
            value = str(item.get("value") or "")
            domain = str(item.get("domain") or "").strip()
            path = str(item.get("path") or "/")
            if not name or not domain:
                continue
            host = domain.lstrip(".")
            sc = SimpleCookie()
            sc[name] = value
            if domain.startswith(".") or host == "dlsite.com":
                sc[name]["domain"] = ".dlsite.com"
                origin = URL("https://www.dlsite.com/")
            else:
                sc[name]["domain"] = host
                origin = URL(f"https://{host}/")
            sc[name]["path"] = path
            jar.update_cookies(sc, response_url=origin)
        return jar


class DlsiteApiClient:
    """Async HTTP client for DLsite Play v4 library and v3 download APIs."""

    def __init__(self, session_store: DlsiteSessionStore) -> None:
        self._sessions = session_store
        self._batch_limit: int = DEFAULT_BATCH_LIMIT

    def _make_session(
        self,
        override_cookies: list[dict[str, Any]] | None = None,
        *,
        total_timeout: float = 30.0,
    ) -> aiohttp.ClientSession:
        jar = self._sessions.build_cookie_jar(override_cookies)
        connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
        return aiohttp.ClientSession(
            connector=connector,
            cookie_jar=jar,
            headers={"User-Agent": USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=total_timeout),
        )

    async def get_customer_id(
        self, override_cookies: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Query ``/api/authorize`` and return the customer_id if signed in."""
        if override_cookies is None and self._sessions.uses_ardia:
            return parse_customer_id(await ardia.query("identity", self._sessions.customer_id))
        async with self._make_session(override_cookies) as session:
            async with session.get(AUTHORIZE_URL) as resp:
                if resp.status == 401:
                    return None
                if resp.status >= 400:
                    raise RuntimeError(f"DLsite authorize returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
                return parse_customer_id(data)

    async def get_content_count(
        self,
        *,
        last: int = 0,
        override_cookies: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Query ``/api/v4/content/count`` and cache its ``page_limit``."""
        if override_cookies is None and self._sessions.uses_ardia:
            data = await ardia.query("count", self._sessions.customer_id)
            if not isinstance(data, dict):
                raise DlsiteAuthError("Ardia session unavailable")
            return data
        async with self._make_session(override_cookies) as session:
            async with session.get(CONTENT_COUNT_URL, params={"last": last}) as resp:
                if resp.status == 401:
                    raise DlsiteAuthError("DLsite session unauthorized")
                if resp.status >= 400:
                    raise RuntimeError(f"DLsite content/count returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    raise TypeError("Unexpected DLsite content/count payload")
                limit = data.get("page_limit")
                if isinstance(limit, int) and limit > 0:
                    self._batch_limit = limit
                return data

    async def validate_session(
        self, override_cookies: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Return ``customer_id`` iff the session passes both authorize and v4 count."""
        try:
            cid = await self.get_customer_id(override_cookies)
            if not cid:
                return None
            await self.get_content_count(override_cookies=override_cookies)
            return cid
        except DlsiteAuthError:
            return None

    async def get_sales(self, *, last: int = 0) -> list[dict[str, Any]]:
        """Fetch the list of owned ``{workno, sales_date}`` records."""
        if self._sessions.uses_ardia:
            return await self._browser_rows("sales")
        async with self._make_session(total_timeout=60.0) as session:
            async with session.get(CONTENT_SALES_URL, params={"last": last}) as resp:
                if resp.status == 401:
                    raise DlsiteAuthError("DLsite session unauthorized")
                if resp.status >= 400:
                    raise RuntimeError(f"DLsite content/sales returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
                if not isinstance(data, list):
                    raise TypeError("Unexpected DLsite content/sales payload")
                return [item for item in data if isinstance(item, dict)]

    async def _fetch_works_chunk(
        self, session: aiohttp.ClientSession, chunk: list[str],
    ) -> tuple[bool, list[dict[str, Any]]]:
        async with session.post(CONTENT_WORKS_URL, json={"worknos": chunk}) as resp:
            if resp.status == 401:
                raise DlsiteAuthError("DLsite session unauthorized")
            if resp.status in (400, 413, 422) and len(chunk) > 50:
                return False, []
            if resp.status >= 400:
                raise RuntimeError(
                    f"DLsite content/works returned HTTP {resp.status}",
                )
            payload = await resp.json(content_type=None)
        batch = payload.get("works", []) if isinstance(payload, dict) else []
        return True, [item for item in batch if isinstance(item, dict)]

    async def _browser_rows(self, operation: str, ids: list[str] | None = None) -> list[dict[str, Any]]:
        rows = await ardia.query(operation, self._sessions.customer_id, ids)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise DlsiteAuthError("Ardia could not read the connected DLsite library")
        return rows

    async def get_works(self, worknos: list[str]) -> list[dict[str, Any]]:
        """Fetch work details using bounded concurrency over one pooled session."""
        if not worknos:
            return []
        if self._sessions.uses_ardia:
            return await self._browser_rows("works", worknos)
        limit = max(1, self._batch_limit)
        async with self._make_session(total_timeout=60.0) as session:
            # Probe first batch to handle server-side chunk size fallback cleanly.
            first_chunk = worknos[:limit]
            ok, first_works = await self._fetch_works_chunk(session, first_chunk)
            if not ok:
                limit = 50
                self._batch_limit = limit
                first_chunk = worknos[:limit]
                _, first_works = await self._fetch_works_chunk(session, first_chunk)
            rest = [
                worknos[i : i + limit]
                for i in range(len(first_chunk), len(worknos), limit)
            ]
            if not rest:
                return first_works
            sem = asyncio.Semaphore(4)

            async def _run(chunk: list[str]) -> list[dict[str, Any]]:
                async with sem:
                    _, items = await self._fetch_works_chunk(session, chunk)
                    return items

            batches = await asyncio.gather(*(_run(c) for c in rest))
            works = list(first_works)
            for batch in batches:
                works.extend(batch)
            return works

    async def resolve_download_plan(self, work_id: str) -> DlsiteDownloadPlan:
        """Resolve a work ID into authenticated download URLs + optional serials."""
        async with self._make_session(total_timeout=30.0) as session:
            async with session.get(
                DOWNLOAD_URL,
                params={"workno": work_id},
                allow_redirects=False,
            ) as resp:
                if resp.status == 401:
                    raise DlsiteAuthError("DLsite session unauthorized")
                if resp.status == 404:
                    raise RuntimeError(f"DLsite work {work_id} download not found")
                location = resp.headers.get("Location", "")
                if not (300 <= resp.status < 400) or not location:
                    raise RuntimeError(
                        f"DLsite download probe returned HTTP {resp.status}",
                    )
                target = urljoin(DOWNLOAD_URL, location)

            kind = classify_download_redirect(target)
            if kind == "restricted":
                raise RuntimeError(f"DLsite restricted access to {work_id} from this region.")
            if kind == "login":
                raise DlsiteAuthError("DLsite login expired. Please sign in again.")
            if kind == "split":
                return await self._resolve_split_plan(session, work_id, target)
            if kind == "serial":
                return await self._resolve_serial_plan(session, work_id, target)
            if kind == "direct":
                serials = await self._probe_optional_serials(session, work_id)
                return DlsiteDownloadPlan(
                    work_id=work_id,
                    urls=(target,),
                    serial_numbers=tuple(serials),
                )
            raise RuntimeError(f"Unsupported DLsite download redirect for {work_id}")

    async def _resolve_split_plan(
        self,
        session: aiohttp.ClientSession,
        work_id: str,
        page_url: str,
    ) -> DlsiteDownloadPlan:
        async with session.get(page_url, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"DLsite split page returned HTTP {resp.status}")
            body = await resp.text(errors="replace")
            final_url = str(resp.url)
        parts = parse_split_download_urls(final_url, body)
        if not parts:
            raise RuntimeError(f"No split archive parts found for {work_id}")
        return DlsiteDownloadPlan(work_id=work_id, urls=tuple(parts))

    async def _resolve_serial_plan(
        self,
        session: aiohttp.ClientSession,
        work_id: str,
        page_url: str,
    ) -> DlsiteDownloadPlan:
        async with session.get(page_url, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"DLsite serial page returned HTTP {resp.status}")
            body = await resp.text(errors="replace")
            final_url = str(resp.url)
        download_url = parse_serial_download_url(final_url, body)
        if not download_url:
            raise RuntimeError(f"No download link found on serial page for {work_id}")
        serials = parse_serial_numbers(body)
        return DlsiteDownloadPlan(
            work_id=work_id,
            urls=(download_url,),
            serial_numbers=tuple(serials),
        )

    async def _probe_optional_serials(
        self,
        session: aiohttp.ClientSession,
        work_id: str,
    ) -> list[DlsiteSerialNumber]:
        url = SERIAL_PAGE_TEMPLATE.format(work_id=work_id)
        try:
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status != 200:
                    return []
                body = await resp.text(errors="replace")
                return parse_serial_numbers(body)
        except Exception:
            return []

    def create_download_session(self) -> aiohttp.ClientSession:
        """Create an authenticated ``ClientSession`` with no total timeout."""
        return self._make_session(total_timeout=0.0)
