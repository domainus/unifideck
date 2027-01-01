"""DMM Game Player v5 async API client (``apidgp-gameplayer.games.dmm.com``).

Supports DMM GAMES and FANZA GAMES installable PC client titles (``GCL``,
``ACL``, ``GMAIN``, ``AMAIN``):
- OAuth login URL + code → ``access_token`` exchange
- Owned / My Games library listing (``/v5/mygames``)
- Install & launch manifest resolution (``/v5/r2/install/*``, ``/v5/r2/launch/*``)
- CloudFront signed CDN file-list parsing
- Game EULA agreement confirmation and hardware verification endpoints
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

from .session import DmmSessionStore

logger = logging.getLogger(__name__)

DGP_API_BASE = "https://apidgp-gameplayer.games.dmm.com"
DGP_LOGIN_SUCCESS_URL = "https://webdgp-gameplayer.games.dmm.com/login/success"
DGP5_VERSION = "5.5.29"
DGP5_ELECTRON_VERSION = "45.3.3"

_CL_TYPES = frozenset({"GCL", "ACL"})
_PKG_TYPES = frozenset({"GMAIN", "AMAIN"})
_SUPPORTED_TYPES = _CL_TYPES | _PKG_TYPES

_DGP_BASE_HEADERS = {
    "Connection": "keep-alive",
    "Client-App": "DMMGamePlayer5",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "empty",
    "Accept-Language": "ja",
    "User-Agent": f"DMMGamePlayer5-Win/{DGP5_VERSION} Electron/{DGP5_ELECTRON_VERSION}",
    "Client-Version": DGP5_VERSION,
}

_CDN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}


class DgpApiError(RuntimeError):
    """Non-100 ``result_code`` returned by DMM Game Player v5 API."""

    def __init__(self, result_code: int, message: str | None = None) -> None:
        self.result_code = result_code
        self.api_error = message or ""
        super().__init__(f"{self.api_error or 'DGP API error'} (result_code: {result_code})")


class DgpAuthError(DgpApiError):
    """``result_code == 203``: DGP access token missing or expired."""


class DgpDeviceCheckError(DgpApiError):
    """``result_code == 307``: Device verification required (email OTP)."""

    def __init__(self, result_code: int = 307, message: str | None = None) -> None:
        super().__init__(result_code, message or "dmm_device_check required")


class DgpAgreementRequiredError(DgpApiError):
    """``result_code == 308``: Game terms of use not yet accepted."""


class DgpRegionError(DgpApiError):
    """``result_code == 801``: Country/region blocked by DMM."""

    def __init__(self, result_code: int = 801, message: str | None = None) -> None:
        detail = f"DMM/FANZA restricted access ({message})" if message else "DMM/FANZA restricted access"
        super().__init__(result_code, detail)


class DgpClientVersionError(DgpApiError):
    """``result_code == 912``: DGP client version header outdated."""


def check_dgp_response(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a DGP v5 JSON envelope and raise typed errors on failure."""
    code = payload.get("result_code")
    if code == 100:
        return payload
    code_int = int(code) if isinstance(code, (int, str)) and str(code).lstrip("-").isdigit() else -1
    msg = str(payload.get("error") or "")
    error_map: dict[int, type[DgpApiError]] = {
        203: DgpAuthError,
        307: DgpDeviceCheckError,
        308: DgpAgreementRequiredError,
        801: DgpRegionError,
        912: DgpClientVersionError,
    }
    exc_cls = error_map.get(code_int, DgpApiError)
    raise exc_cls(code_int, msg)


@dataclass(frozen=True)
class DgpFileEntry:
    """One file entry from a DGP CDN ``file_list`` manifest."""

    local_path: str
    url_path: str
    size: int
    md5_hash: str
    timestamp_ms: int
    check_hash: bool
    force_delete: bool


@dataclass(frozen=True)
class DgpFileList:
    """Parsed CDN file list + CloudFront query signature parameters."""

    domain: str
    signature_params: dict[str, str]
    files: tuple[DgpFileEntry, ...]


def parse_cloudfront_signature(sign: str) -> dict[str, str]:
    """Extract CloudFront query params from a DGP ``sign`` cookie string."""
    parsed = {
        k.strip(): v.strip()
        for k, v in parse_qsl((sign or "").replace(";", "&"))
    }
    policy = parsed.get("CloudFront-Policy", "")
    signature = parsed.get("CloudFront-Signature", "")
    key_pair_id = parsed.get("CloudFront-Key-Pair-Id", "")
    if not (policy and signature and key_pair_id):
        raise RuntimeError("DMM Game Player response missing CloudFront signature")
    return {
        "Policy": policy,
        "Signature": signature,
        "Key-Pair-Id": key_pair_id,
    }


def _parse_file_entry(raw: dict[str, Any]) -> DgpFileEntry:
    return DgpFileEntry(
        local_path=str(raw.get("local_path") or ""),
        url_path=str(raw.get("path") or "").lstrip("/"),
        size=int(raw.get("size") or 0),
        md5_hash=str(raw.get("hash") or "").lower(),
        timestamp_ms=int(raw.get("timestamp") or 0),
        check_hash=bool(raw.get("check_hash_flg", True)),
        force_delete=bool(raw.get("force_delete_flg", False)),
    )


def _endpoint_for(game_type: str, cl_path: str, pkg_path: str) -> str:
    upper = game_type.upper()
    if upper in _CL_TYPES:
        return cl_path
    if upper in _PKG_TYPES:
        return pkg_path
    raise ValueError(f"Unsupported DMM Game Player game_type: {game_type!r}")


class DmmDgpApiClient:
    """Async client for DMM Game Player v5 APIs."""

    def __init__(self, session_store: DmmSessionStore) -> None:
        self._sessions = session_store

    def _headers(self, override_token: str | None = None) -> dict[str, str]:
        headers = dict(_DGP_BASE_HEADERS)
        token = (
            override_token.strip()
            if override_token is not None
            else self._sessions.dgp_access_token
        )
        if token:
            headers["actauth"] = token
        return headers

    def _make_session(
        self,
        *,
        cdn: bool = False,
        total_timeout: float = 30.0,
        override_token: str | None = None,
    ) -> aiohttp.ClientSession:
        connector = aiohttp.TCPConnector(ssl=ssl_ctx_strict())
        headers = _CDN_HEADERS if cdn else self._headers(override_token)
        cookie_jar = None if cdn else self._sessions.build_region_cookie_jar()
        return aiohttp.ClientSession(
            connector=connector,
            cookie_jar=cookie_jar,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=total_timeout),
        )

    async def _post_dgp(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        include_device: bool = False,
        override_token: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = dict(payload or {})
        if include_device:
            body.update(self._sessions.ensure_device_identity())
        url = f"{DGP_API_BASE}{path}"
        async with self._make_session(override_token=override_token) as session:
            async with session.post(url, json=body) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"DGP POST {path} returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
        if not isinstance(data, dict):
            raise TypeError(f"Unexpected DGP JSON payload from {path}")
        return check_dgp_response(data)

    async def _get_dgp(self, path_or_url: str) -> dict[str, Any]:
        url = (
            path_or_url
            if path_or_url.startswith("http")
            else f"{DGP_API_BASE}{path_or_url}"
        )
        async with self._make_session(total_timeout=60.0) as session:
            async with session.get(url) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"DGP GET {path_or_url} returned HTTP {resp.status}")
                data = await resp.json(content_type=None)
        if not isinstance(data, dict):
            raise TypeError(f"Unexpected DGP JSON payload from {path_or_url}")
        return check_dgp_response(data)

    async def get_login_url(self) -> str:
        """Request the DMM Game Player OAuth login URL."""
        res = await self._post_dgp("/v5/auth/login/url", {"prompt": ""})
        url = str((res.get("data") or {}).get("url") or "").strip()
        if not url:
            raise RuntimeError("DGP /v5/auth/login/url returned no URL")
        return url

    async def exchange_code(self, code: str) -> str:
        """Exchange a ``login/success?code=...`` value for a DGP access token."""
        res = await self._post_dgp("/v5/auth/accesstoken/issue", {"code": code})
        token = str((res.get("data") or {}).get("access_token") or "").strip()
        if not token:
            raise RuntimeError("DGP /v5/auth/accesstoken/issue returned no token")
        return token

    async def validate_token(self, override_token: str | None = None) -> bool:
        """Return True if the DGP access token is accepted by ``/v5/userinfo``."""
        token = (
            override_token.strip()
            if override_token is not None
            else self._sessions.dgp_access_token
        )
        if not token:
            return False
        try:
            await self._post_dgp("/v5/userinfo", override_token=token)
            return True
        except DgpAuthError:
            return False
        except Exception as exc:
            logger.debug("[DmmDgpApi] validate_token failed: %s", exc)
            return False

    async def get_my_games(self) -> list[dict[str, Any]]:
        """Return installable PC titles from the user's DGP My Games list."""
        res = await self._post_dgp("/v5/mygames", {"user_os": "win"})
        raw = res.get("data")
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            if not entry.get("is_game_requires_install"):
                continue
            gtype = str(entry.get("type") or "").upper()
            if gtype not in _SUPPORTED_TYPES:
                continue
            out.append(entry)
        return out

    async def get_install_info(self, product_id: str, game_type: str) -> dict[str, Any]:
        """Fetch install manifest, file list URL, and CloudFront signature."""
        path = _endpoint_for(game_type, "/v5/r2/install/cl", "/v5/r2/install/pkg")
        res = await self._post_dgp(
            path,
            {"product_id": product_id, "game_type": game_type, "game_os": "win"},
            include_device=True,
        )
        data = res.get("data")
        if not isinstance(data, dict):
            raise TypeError(f"Empty DGP install data for {product_id}")
        return data

    async def get_launch_info(self, product_id: str, game_type: str) -> dict[str, Any]:
        """Fetch per-launch exe path, execute_args, version, and optional DRM token."""
        path = _endpoint_for(game_type, "/v5/r2/launch/cl", "/v5/r2/launch/pkg")
        res = await self._post_dgp(
            path,
            {
                "product_id": product_id,
                "game_type": game_type,
                "game_os": "win",
                "launch_type": "LIB",
            },
            include_device=True,
        )
        data = res.get("data")
        if not isinstance(data, dict):
            raise TypeError(f"Empty DGP launch data for {product_id}")
        return data

    async def fetch_file_list(self, sign: str, file_list_url: str) -> DgpFileList:
        """Download and parse the CDN ``file_list`` for an install/update."""
        res = await self._get_dgp(file_list_url)
        data = res.get("data")
        if not isinstance(data, dict):
            raise TypeError("Empty DGP file_list payload")
        domain = str(data.get("domain") or "").rstrip("/")
        raw_files = data.get("file_list") or []
        entries = tuple(
            _parse_file_entry(item)
            for item in raw_files
            if isinstance(item, dict) and item.get("local_path")
        )
        return DgpFileList(
            domain=domain,
            signature_params=parse_cloudfront_signature(sign),
            files=entries,
        )

    async def confirm_agreement(self, product_id: str, game_type: str) -> None:
        """Record agreement to a DGP title's terms of use before install."""
        path = _endpoint_for(
            game_type,
            "/v5/agreement/confirm/client",
            "/v5/agreement/confirm/pkg",
        )
        await self._post_dgp(
            path, {"product_id": product_id, "is_notification": False},
        )

    async def get_store_button_size(
        self, product_id: str, game_type: str,
    ) -> int | None:
        """Query DGP store button info for a title's download size in bytes."""
        try:
            res = await self._post_dgp(
                "/v5/detail/buttoninfo",
                {"product_id": product_id, "game_type": game_type, "game_os": "win"},
                include_device=True,
            )
        except Exception:
            return None
        buttons = res.get("data")
        if not isinstance(buttons, list):
            return None
        for btn in buttons:
            info = btn.get("download_game_info") if isinstance(btn, dict) else None
            if not isinstance(info, dict):
                continue
            if str(info.get("product_id") or "") == product_id:
                size = info.get("file_size")
                if isinstance(size, int) and size > 0:
                    return size
        return None

    async def request_hardware_code(self) -> None:
        """Ask DMM to email a 6-digit device verification code."""
        await self._post_dgp("/v5/hardwarecode", include_device=True)

    async def confirm_hardware_code(self, hardware_name: str, auth_code: str) -> None:
        """Confirm this device fingerprint using the emailed verification code."""
        await self._post_dgp(
            "/v5/hardwareconf",
            {"hardware_name": hardware_name, "auth_code": auth_code.strip()},
            include_device=True,
        )

    def create_cdn_session(self) -> aiohttp.ClientSession:
        """Create a CDN download session with no total timeout."""
        return self._make_session(cdn=True, total_timeout=0.0)
