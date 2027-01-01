"""FANZA / DMM session persistence, cookie hygiene, and game-ID codecs.

Stores both web session cookies (for FANZA Doujin & DLsoft) and the DMM Game
Player v5 ``access_token`` + stable device fingerprint in a single owner-only
file (``~/.local/share/unifideck/dmm_session.json``, mode 0600).
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import aiohttp
from yarl import URL

logger = logging.getLogger(__name__)

DEFAULT_SESSION_FILE = "~/.local/share/unifideck/dmm_session.json"

_ALLOWED_COOKIE_DOMAINS = frozenset({
    "dmm.co.jp",
    "www.dmm.co.jp",
    "dlsoft.dmm.co.jp",
    "accounts.dmm.co.jp",
    "dmm.com",
    "www.dmm.com",
    "accounts.dmm.com",
    "games.dmm.com",
    "games.dmm.co.jp",
})

STALE_WEB_SESSION_COOKIES = frozenset({
    "ec_session",
    "laravel_session",
    "INT_SESID",
    "XSRF-TOKEN",
})

# DMM's web and Game Player APIs check these region flags even when the
# request comes from outside Japan.  The remedied-check value is the flag
# used by community DMM region-pass scripts.  Keep both domains so the
# FANZA pages, download proxy and DMM Game Player API all see it.
DMM_REGION_DOMAINS = (".dmm.co.jp", ".dmm.com")
DMM_REGION_COOKIES = (
    ("ckcy_remedied_check", "ec_mrnhbtk"),
    ("ckcy", "1"),
    ("cklg", "ja"),
)


def _put_cookie(
    jar: aiohttp.CookieJar,
    name: str,
    value: str,
    domain: str,
    path: str = "/",
) -> None:
    cookie = SimpleCookie()
    cookie[name] = value
    cookie[name]["domain"] = domain
    cookie[name]["path"] = path
    jar.update_cookies(cookie, response_url=URL(f"https://www{domain}/"))


_JUNK_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9]{40}$")
_DGP_GAME_TYPES = frozenset({"GCL", "ACL", "GMAIN", "AMAIN"})


def generate_device_identity() -> dict[str, str]:
    """Generate a stable randomized Windows device fingerprint for DGP v5."""
    mac_hex = secrets.token_hex(6)
    mac_address = ":".join(mac_hex[i : i + 2] for i in range(0, 12, 2))
    return {
        "mac_address": mac_address,
        "hdd_serial": secrets.token_hex(32),
        "motherboard": secrets.token_hex(32),
        "user_os": "win",
    }


def make_doujin_id(content_id: str) -> str:
    """Build a collision-free Unifideck game_id for a FANZA Doujin title."""
    return f"doujin_{content_id.strip()}"


def make_dlsoft_id(product_id: str) -> str:
    """Build a collision-free Unifideck game_id for a FANZA DLsoft title."""
    return f"dlsoft_{product_id.strip()}"


def make_dgp_id(game_type: str, product_id: str) -> str:
    """Build a collision-free Unifideck game_id for a DMM Game Player title."""
    return f"dgp_{game_type.strip().upper()}_{product_id.strip()}"


def parse_dmm_game_id(game_id: str) -> tuple[str, str, str]:
    """Split a DMM ``game_id`` into ``(floor, raw_id, game_type)``.

    Returns:
        - ``("doujin", content_id, "")``
        - ``("dlsoft", product_id, "")``
        - ``("dgp", product_id, game_type)``
    """
    if game_id.startswith("doujin_"):
        return "doujin", game_id[len("doujin_") :], ""
    if game_id.startswith("dlsoft_"):
        return "dlsoft", game_id[len("dlsoft_") :], ""
    if game_id.startswith("dgp_"):
        rest = game_id[len("dgp_") :]
        game_type, sep, product_id = rest.partition("_")
        if sep and game_type.upper() in _DGP_GAME_TYPES and product_id:
            return "dgp", product_id, game_type.upper()
    return "unknown", game_id, ""


def _is_oversized_junk_cookie(name: str, value: str) -> bool:
    """True for DMM's 40-char `/dc` tracking cookies that trigger nginx 400."""
    return bool(_JUNK_COOKIE_NAME_RE.match(name)) and len(value) > 200


def filter_dmm_cookies(raw_cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only relevant DMM/FANZA cookies, dropping Cloudflare & nginx junk."""
    kept: list[dict[str, Any]] = []
    for cookie in raw_cookies:
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "")
        domain = str(cookie.get("domain") or "").strip().lstrip(".").lower()
        if not name or domain not in _ALLOWED_COOKIE_DOMAINS:
            continue
        if name.startswith(("cf_", "__cf")):
            continue
        if _is_oversized_junk_cookie(name, value):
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


def _cookie_origin(domain: str) -> tuple[str, URL]:
    host = domain.lstrip(".")
    if domain.startswith(".") or host in ("dmm.co.jp", "dmm.com"):
        root = f".{host}"
        return root, URL(f"https://www.{host}/")
    return host, URL(f"https://{host}/")


def _jar_to_cookie_dicts(jar: aiohttp.abc.AbstractCookieJar) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for morsel in jar:
        domain = str(morsel["domain"] or "").strip()
        if not domain:
            continue
        out.append({
            "name": morsel.key,
            "value": morsel.value,
            "domain": domain,
            "path": str(morsel["path"] or "/"),
            "secure": bool(morsel["secure"]),
            "httpOnly": bool(morsel["httponly"]),
            "expires": None,
        })
    return filter_dmm_cookies(out)


class DmmSessionStore:
    """Persists DMM/FANZA web cookies, DGP token, and device identity (0600)."""

    def __init__(self, session_file: str = DEFAULT_SESSION_FILE) -> None:
        self._raw_path = session_file
        self._data: dict[str, Any] = {}
        self._load()

    @property
    def path(self) -> Path:
        raw = os.path.expandvars(self._raw_path)
        return Path(raw).expanduser()

    def _load(self) -> None:
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = loaded
        except Exception as exc:
            logger.warning("[DmmSession] Could not read session file: %s", exc)
            self._data = {}

    def _write(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(self.path)
        except Exception:
            logger.exception("[DmmSession] Could not save session file")

    def ensure_device_identity(self) -> dict[str, str]:
        """Return the persisted DGP device identity, generating one once."""
        dev = self._data.get("device")
        if (
            isinstance(dev, dict)
            and dev.get("mac_address")
            and dev.get("hdd_serial")
            and dev.get("motherboard")
        ):
            return {
                "mac_address": str(dev["mac_address"]),
                "hdd_serial": str(dev["hdd_serial"]),
                "motherboard": str(dev["motherboard"]),
                "user_os": "win",
            }
        generated = generate_device_identity()
        self._data["device"] = generated
        if self.has_session():
            self._write()
        return generated

    def save(
        self,
        *,
        cookies: list[dict[str, Any]] | None = None,
        dgp_access_token: str | None = None,
    ) -> None:
        """Persist updated web cookies and/or DGP v5 access token."""
        if cookies is not None:
            self._data["cookies"] = filter_dmm_cookies(cookies)
        if dgp_access_token is not None:
            self._data["dgp_access_token"] = dgp_access_token.strip()
        self._data.setdefault("device", generate_device_identity())
        self._write()

    def update_web_cookies_from_jar(self, jar: aiohttp.abc.AbstractCookieJar) -> None:
        """Merge refreshed cookies from an aiohttp CookieJar back to disk."""
        fresh = _jar_to_cookie_dicts(jar)
        if not fresh:
            return
        merged: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in self.cookies:
            key = (item["name"], item["domain"].lstrip(".").lower(), item["path"])
            merged[key] = item
        for item in fresh:
            key = (item["name"], item["domain"].lstrip(".").lower(), item["path"])
            merged[key] = item
        self._data["cookies"] = list(merged.values())
        self._write()

    def clear_dgp_token(self) -> None:
        """Drop an expired DGP token while preserving web cookies."""
        if "dgp_access_token" in self._data:
            self._data["dgp_access_token"] = ""
            self._write()

    def clear(self) -> None:
        """Delete the saved session file and clear in-memory state."""
        self._data = {}
        try:
            if self.path.exists():
                self.path.unlink()
        except Exception as exc:
            logger.warning("[DmmSession] Could not remove session file: %s", exc)

    @property
    def cookies(self) -> list[dict[str, Any]]:
        raw = self._data.get("cookies")
        return list(raw) if isinstance(raw, list) else []

    @property
    def dgp_access_token(self) -> str:
        return str(self._data.get("dgp_access_token") or "").strip()

    def has_web_session(self) -> bool:
        return bool(self.cookies)

    def has_dgp_session(self) -> bool:
        return bool(self.dgp_access_token)

    def has_session(self) -> bool:
        return self.has_web_session() or self.has_dgp_session()

    def _add_region_cookies(self, jar: aiohttp.CookieJar) -> None:
        for root_domain in DMM_REGION_DOMAINS:
            for name, value in DMM_REGION_COOKIES:
                _put_cookie(jar, name, value, root_domain)

    def build_cookie_jar(
        self,
        override_cookies: list[dict[str, Any]] | None = None,
        *,
        drop_stale: bool = False,
    ) -> aiohttp.CookieJar:
        """Build an ``aiohttp.CookieJar`` with DMM cookies + region flags."""
        jar = aiohttp.CookieJar()
        items = override_cookies if override_cookies is not None else self.cookies
        for item in items:
            name = str(item.get("name") or "")
            value = str(item.get("value") or "")
            domain = str(item.get("domain") or "").strip()
            path = str(item.get("path") or "/")
            if not name or not domain:
                continue
            if drop_stale and name in STALE_WEB_SESSION_COOKIES:
                continue
            norm_domain, origin = _cookie_origin(domain)
            sc = SimpleCookie()
            sc[name] = value
            sc[name]["domain"] = norm_domain
            sc[name]["path"] = path
            jar.update_cookies(sc, response_url=origin)

        # Always assert age_check_done=1 and the region-pass flags so adult,
        # doujin and DLsoft requests are not redirected to an age or region
        # notice when egress is outside Japan.
        for root_domain in DMM_REGION_DOMAINS:
            _put_cookie(jar, "age_check_done", "1", root_domain)
        self._add_region_cookies(jar)
        return jar

    def build_region_cookie_jar(self) -> aiohttp.CookieJar:
        """Minimal cookie jar for DMM Game Player API calls outside Japan."""
        jar = aiohttp.CookieJar()
        self._add_region_cookies(jar)
        return jar
