"""HTTP client for the Unifideck Self-Hosted Store API."""

from __future__ import annotations

import logging
import ssl
from typing import Any
from urllib.parse import urlparse

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_ctx_strict

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_INFO_TIMEOUT_S = 15
_CATALOG_TIMEOUT_S = 60
_DOWNLOAD_TIMEOUT_S = 3600


def _ssl_option(verify_ssl: bool) -> ssl.SSLContext | bool:
    """Return strict certifi-backed SSLContext when verifying, else False.

    Decky Loader's bundled Python does not load SteamOS's system CA bundle
    when ``aiohttp.TCPConnector(ssl=True)`` is used directly, causing valid
    HTTPS endpoints (e.g. Let's Encrypt) to fail with
    ``SSLCertVerificationError``. ``ssl_ctx_strict()`` combines the system
    trust store with the vendored ``certifi`` roots.
    """
    return ssl_ctx_strict() if verify_ssl else False


class SelfHostedApiError(RuntimeError):
    """Raised when the self-hosted store server cannot be reached or rejects a request."""

    def __init__(self, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def normalize_server_url(raw: str) -> str:
    """Validate and normalize a self-hosted store base URL."""
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        raise ValueError("Server URL is required")
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Server URL must be a valid http:// or https:// address")
    return cleaned


def build_auth_headers(api_token: str = "") -> dict[str, str]:
    """Return standard request headers including optional Bearer token."""
    headers: dict[str, str] = {"User-Agent": _UA}
    tok = api_token.strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


class SelfHostedApiClient:
    """Thin async client for ``/api/v1/info``, ``/api/v1/catalog``, and downloads."""

    async def get_info(
        self,
        server_url: str,
        *,
        api_token: str = "",
        verify_ssl: bool = True,
    ) -> dict[str, Any]:
        url = f"{server_url.rstrip('/')}/api/v1/info"
        connector = aiohttp.TCPConnector(ssl=_ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=_INFO_TIMEOUT_S)
        try:
            async with (
                aiohttp.ClientSession(
                    connector=connector,
                    timeout=timeout,
                    headers=build_auth_headers(api_token),
                ) as session,
                session.get(url) as resp,
            ):
                if resp.status in (401, 403):
                    raise SelfHostedApiError("invalid_credentials", status=resp.status)
                if resp.status != 200:
                    raise SelfHostedApiError(
                        f"Server returned HTTP {resp.status}", status=resp.status,
                    )
                data = await resp.json(content_type=None)
        except SelfHostedApiError:
            raise
        except Exception as exc:
            raise SelfHostedApiError(f"Could not reach server: {exc}") from exc

        if not isinstance(data, dict) or not data.get("ok"):
            raise SelfHostedApiError("Server is not a valid Unifideck Self-Hosted Store")
        return data

    async def get_catalog(
        self,
        server_url: str,
        *,
        api_token: str = "",
        verify_ssl: bool = True,
    ) -> dict[str, Any]:
        url = f"{server_url.rstrip('/')}/api/v1/catalog"
        connector = aiohttp.TCPConnector(ssl=_ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=_CATALOG_TIMEOUT_S)
        try:
            async with (
                aiohttp.ClientSession(
                    connector=connector,
                    timeout=timeout,
                    headers=build_auth_headers(api_token),
                ) as session,
                session.get(url) as resp,
            ):
                if resp.status in (401, 403):
                    raise SelfHostedApiError("invalid_credentials", status=resp.status)
                if resp.status != 200:
                    raise SelfHostedApiError(
                        f"Catalog returned HTTP {resp.status}", status=resp.status,
                    )
                data = await resp.json(content_type=None)
        except SelfHostedApiError:
            raise
        except Exception as exc:
            raise SelfHostedApiError(f"Catalog fetch failed: {exc}") from exc

        if not isinstance(data, dict) or not isinstance(data.get("games"), list):
            raise SelfHostedApiError("Catalog response missing games list")
        return data

    def create_download_session(
        self,
        *,
        api_token: str = "",
        verify_ssl: bool = True,
    ) -> aiohttp.ClientSession:
        connector = aiohttp.TCPConnector(ssl=_ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=_DOWNLOAD_TIMEOUT_S)
        return aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers=build_auth_headers(api_token),
        )
