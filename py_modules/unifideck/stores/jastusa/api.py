"""JAST USA API v2 async client (``https://app.jaststore.com/api/v2/``).

Endpoints:
- ``POST /shop/customers/token`` — email/password login → JWT + refresh_token
- ``GET  /shop/authentication-refresh?refresh_token=...`` — JWT refresh
- ``GET  /shop/account/user-games`` — paginated owned products
- ``GET  /shop/account/game-translations/{id}`` — downloadable game/patch/extra links
- ``POST /shop/account/user-games/generate-link`` — signed CDN download URL
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

logger = logging.getLogger(__name__)

BASE_API_URL = "https://app.jaststore.com/api/v2/"
TOKEN_URL = f"{BASE_API_URL}shop/customers/token"
REFRESH_URL = f"{BASE_API_URL}shop/authentication-refresh"
USER_GAMES_URL = f"{BASE_API_URL}shop/account/user-games"
GAME_TRANSLATIONS_TEMPLATE = (
    f"{BASE_API_URL}shop/account/game-translations/{{translation_id}}"
)
GENERATE_LINK_URL = f"{BASE_API_URL}shop/account/user-games/generate-link"

DEFAULT_LOCALE = "en_US"
USER_AGENT = "Unifideck/1.0 (JAST USA)"


class JastUsaAuthError(RuntimeError):
    """Raised when JAST USA rejects credentials or an access token."""


@dataclass(frozen=True)
class JastDownloadLink:
    """One downloadable file entry from ``gamePathLinks``."""

    game_id: int
    game_link_id: int
    label: str
    platforms: tuple[str, ...]
    version: str = ""


def select_translation_id(translations: Any) -> int | None:
    """Pick the preferred translation ID from a JAST ``translations`` object."""
    if not isinstance(translations, dict):
        return None
    for locale in ("en_US", "ja", "zh_Hans", "zh_Hant"):
        entry = translations.get(locale)
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            return int(entry["id"])
    for entry in translations.values():
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            return int(entry["id"])
    return None


def parse_game_links(raw_links: Any) -> list[JastDownloadLink]:
    """Normalise raw ``gamePathLinks`` entries into typed objects."""
    if not isinstance(raw_links, list):
        return []
    out: list[JastDownloadLink] = []
    for item in raw_links:
        if not isinstance(item, dict):
            continue
        gid = item.get("gameId")
        lid = item.get("gameLinkId")
        if not isinstance(gid, int) or not isinstance(lid, int):
            continue
        raw_platforms = item.get("platforms")
        platforms = tuple(
            str(p).strip() for p in (raw_platforms or []) if isinstance(p, str)
        )
        out.append(
            JastDownloadLink(
                game_id=gid,
                game_link_id=lid,
                label=str(item.get("label") or f"download-{lid}"),
                platforms=platforms,
                version=str(item.get("version") or ""),
            ),
        )
    return out


def _version_sort_key(version: str) -> tuple[tuple[int, int, str], ...]:
    """Build a natural-sort key so ``v1.10`` sorts newer than ``v1.2``."""
    tokens = re.findall(r"\d+|[a-zA-Z]+", version.strip().lstrip("vV"))
    return tuple(
        (1, int(tok), "") if tok.isdigit() else (0, 0, tok.lower())
        for tok in tokens
    )


def _filter_latest_version(links: list[JastDownloadLink]) -> list[JastDownloadLink]:
    """Keep only the newest versioned build when multiple versions coexist.

    Preserves multi-part sets (e.g. ``Installer`` with ``v1.0`` plus
    ``Installer Part 1..6`` with empty version) because there is at most one
    distinct non-empty version across the group.
    """
    if len(links) <= 1:
        return links
    versions = {link.version.strip() for link in links if link.version.strip()}
    if len(versions) <= 1:
        return links
    latest = max(versions, key=_version_sort_key)
    return [link for link in links if link.version.strip() == latest]


def select_game_links(
    links: list[JastDownloadLink],
) -> tuple[list[JastDownloadLink], bool]:
    """Choose the best downloadable build(s) for SteamOS/Linux.

    Prefers native Linux builds when offered (matching itch.io's standing
    preference), falling back to Windows builds (run via Proton/umu), and
    filtering out macOS-only entries. When multiple distinct versioned builds
    are listed for the chosen platform, keeps only the latest version while
    preserving multi-part sibling files.

    Returns ``(chosen_links, prefer_native)``.
    """
    linux_links = [
        link for link in links
        if any(p.lower() == "linux" for p in link.platforms)
    ]
    if linux_links:
        return _filter_latest_version(linux_links), True

    windows_links = [
        link for link in links
        if any(p.lower() == "windows" for p in link.platforms)
    ]
    if windows_links:
        return _filter_latest_version(windows_links), False

    untagged = [link for link in links if not link.platforms]
    return _filter_latest_version(untagged), False


def _auth_headers(token: str) -> dict[str, str]:
    decoded = urllib.parse.unquote(token)
    return {
        "Authorization": f"Bearer {decoded}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


class JastUsaApiClient:
    """Async aiohttp client for JAST USA API v2."""

    def _session(self, *, total_timeout: float = 30.0) -> aiohttp.ClientSession:
        connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
        return aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=total_timeout),
        )

    async def authenticate(
        self,
        email: str,
        password: str,
        *,
        remember_me: bool = True,
    ) -> dict[str, Any]:
        """Exchange email + password for a JWT and refresh token."""
        payload = {
            "email": email.strip(),
            "password": password,
            "remember_me": 1 if remember_me else 0,
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        async with self._session() as session:
            async with session.post(TOKEN_URL, json=payload, headers=headers) as resp:
                if resp.status == 401:
                    raise JastUsaAuthError("Invalid JAST USA email or password")
                if resp.status >= 400:
                    raise RuntimeError(f"JAST USA login returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
                if not isinstance(data, dict) or not data.get("token"):
                    raise RuntimeError("JAST USA login response missing token")
                return data

    async def refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        """Refresh an expired JWT using the persisted ``refresh_token``."""
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        async with self._session() as session:
            async with session.get(
                REFRESH_URL,
                params={"refresh_token": refresh_token},
                headers=headers,
            ) as resp:
                if resp.status == 401:
                    raise JastUsaAuthError("JAST USA refresh token expired")
                if resp.status >= 400:
                    raise RuntimeError(f"JAST USA refresh returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
                if not isinstance(data, dict) or not data.get("token"):
                    raise RuntimeError("JAST USA refresh response missing token")
                return data

    async def get_user_games(self, token: str) -> list[dict[str, Any]]:
        """Fetch every page of owned products from ``user-games``."""
        headers = _auth_headers(token)
        products: list[dict[str, Any]] = []
        page = 1
        async with self._session(total_timeout=60.0) as session:
            while True:
                params: dict[str, str | int] = {
                    "localeCode": DEFAULT_LOCALE,
                    "phrase": "",
                    "page": page,
                    "itemsPerPage": 1000,
                }
                async with session.get(
                    USER_GAMES_URL, params=params, headers=headers,
                ) as resp:
                    if resp.status == 404:
                        break
                    if resp.status == 401:
                        raise JastUsaAuthError("JAST USA token unauthorized")
                    if resp.status >= 400:
                        raise RuntimeError(
                            f"JAST USA user-games page {page} returned HTTP {resp.status}",
                        )
                    payload = await resp.json(content_type=None)
                if not isinstance(payload, dict):
                    break
                page_items = payload.get("products")
                if not isinstance(page_items, list) or not page_items:
                    break
                products.extend(p for p in page_items if isinstance(p, dict))
                total_pages = int(payload.get("pages") or 1)
                if page >= total_pages:
                    break
                page += 1
        return products

    async def get_game_translations(
        self, token: str, translation_id: int,
    ) -> dict[str, Any]:
        """Fetch downloadable game/patch/extra links for *translation_id*."""
        url = GAME_TRANSLATIONS_TEMPLATE.format(translation_id=translation_id)
        async with self._session() as session:
            async with session.get(url, headers=_auth_headers(token)) as resp:
                if resp.status == 401:
                    raise JastUsaAuthError("JAST USA token unauthorized")
                if resp.status >= 400:
                    raise RuntimeError(
                        f"JAST USA game-translations returned HTTP {resp.status}",
                    )
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    raise TypeError("Unexpected JAST USA translations response")
                return data

    async def generate_download_link(
        self,
        token: str,
        game_id: int,
        game_link_id: int,
        *,
        mark_downloaded: bool = True,
    ) -> str:
        """Request a temporary signed CDN download URL for one file."""
        body = {
            "downloaded": mark_downloaded,
            "gameId": game_id,
            "gameLinkId": game_link_id,
            "type": "default",
        }
        headers = {**_auth_headers(token), "Content-Type": "application/json"}
        async with self._session() as session:
            async with session.post(
                GENERATE_LINK_URL, json=body, headers=headers,
            ) as resp:
                if resp.status == 401:
                    raise JastUsaAuthError("JAST USA token unauthorized")
                if resp.status >= 400:
                    raise RuntimeError(
                        f"JAST USA generate-link returned HTTP {resp.status}",
                    )
                data = await resp.json(content_type=None)
                url = data.get("url") if isinstance(data, dict) else None
                if not isinstance(url, str) or not url:
                    raise RuntimeError("JAST USA generate-link response missing url")
                return url

    async def head_content_length(self, url: str) -> int | None:
        """Probe a signed download URL for its ``Content-Length``."""
        try:
            async with self._session(total_timeout=15.0) as session:
                async with session.head(url, allow_redirects=True) as resp:
                    cl = resp.headers.get("Content-Length", "")
                    if cl.isdigit():
                        return int(cl)
        except Exception as exc:
            logger.debug("[JastUsaApi] HEAD size check failed: %s", exc)
        return None

    def create_download_session(self) -> aiohttp.ClientSession:
        """Create an ``aiohttp.ClientSession`` with no total timeout for streaming."""
        return self._session(total_timeout=0.0)
