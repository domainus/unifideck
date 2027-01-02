"""RomM 5.x REST API client (platforms, ROMs, firmware, saves, pairing)."""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp

from unifideck.core.net.ssl_helpers import ssl_option

logger = logging.getLogger(__name__)

_UA = "OpenAI File Downloader, XaiImageApiFetch/1.0"
_TIMEOUT_SECONDS = 15.0
_DOWNLOAD_TIMEOUT_SECONDS = 3600.0
_PAGE_LIMIT = 200


class RommApiError(RuntimeError):
    """Raised when a RomM API request fails."""

    def __init__(self, message: str, *, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def normalize_server_url(raw_url: str) -> str:
    """Validate and normalize a RomM base URL (``http://`` or ``https://``)."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("Server URL is required")
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Server URL must be a valid http:// or https:// address")
    return cleaned


def build_auth_headers(
    *,
    api_token: str = "",
    username: str = "",
    password: str = "",
) -> dict[str, str]:
    """Return HTTP auth headers for Bearer client token or Basic auth."""
    headers: dict[str, str] = {"User-Agent": _UA}
    tok = (api_token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        return headers
    if username or password:
        raw = f"{username}:{password}".encode()
        encoded = base64.b64encode(raw).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    return headers


def resolve_asset_url(server_url: str, raw_path: str | None) -> str:
    """Resolve a RomM relative or absolute asset/cover URL."""
    if not isinstance(raw_path, str):
        return ""
    cleaned = raw_path.strip()
    if not cleaned:
        return ""
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    base = server_url.rstrip("/")
    suffix = cleaned if cleaned.startswith("/") else f"/{cleaned}"
    return f"{base}{suffix}"


def rom_download_url(server_url: str, rom_id: str | int, file_name: str) -> str:
    """Build the RomM ROM content download URL."""
    encoded = quote(file_name, safe="")
    return f"{server_url.rstrip('/')}/api/roms/{rom_id}/content/{encoded}"


def firmware_download_url(server_url: str, firmware_id: str | int, file_name: str) -> str:
    """Build the RomM firmware/BIOS download URL."""
    encoded = quote(file_name, safe="")
    return f"{server_url.rstrip('/')}/api/firmware/{firmware_id}/content/{encoded}"


class RommApiClient:
    """Async HTTP client for RomM 5.x servers."""

    def create_download_session(
        self,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> aiohttp.ClientSession:
        """Create an authenticated ``aiohttp.ClientSession`` for large downloads."""
        connector = aiohttp.TCPConnector(ssl=ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=_DOWNLOAD_TIMEOUT_SECONDS, sock_read=120.0)
        headers = {"User-Agent": _UA, **auth_headers}
        return aiohttp.ClientSession(connector=connector, timeout=timeout, headers=headers)

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        verify_ssl: bool = True,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        connector = aiohttp.TCPConnector(ssl=ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
        req_headers = {"User-Agent": _UA, "Accept": "application/json", **headers}
        try:
            async with (
                aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
                session.request(
                    method, url, headers=req_headers, params=params, json=json_body,
                ) as resp,
            ):
                if resp.status in (401, 403):
                    raise RommApiError("invalid_credentials", status=resp.status)
                if resp.status >= 400:
                    text = (await resp.text(errors="replace"))[:200]
                    raise RommApiError(
                        f"HTTP {resp.status}: {text}", status=resp.status,
                    )
                if resp.status == 204:
                    return {}
                return await resp.json(content_type=None)
        except RommApiError:
            raise
        except Exception as exc:
            raise RommApiError(f"connection_failed: {exc}") from exc

    async def get_heartbeat(
        self, server_url: str, *, verify_ssl: bool = True,
    ) -> dict[str, Any]:
        """Read RomM ``/api/heartbeat`` (server version and capabilities)."""
        url = f"{server_url.rstrip('/')}/api/heartbeat"
        data = await self._request_json("GET", url, headers={}, verify_ssl=verify_ssl)
        return data if isinstance(data, dict) else {}

    async def exchange_pairing_code(
        self,
        server_url: str,
        pairing_code: str,
        *,
        verify_ssl: bool = True,
    ) -> str:
        """Exchange a RomM 5.x short pairing code for a long-lived ``rmm_`` token."""
        url = f"{server_url.rstrip('/')}/api/client-tokens/exchange"
        code = pairing_code.strip()
        data = await self._request_json(
            "POST",
            url,
            headers={"Content-Type": "application/json"},
            verify_ssl=verify_ssl,
            json_body={"code": code},
        )
        if isinstance(data, dict):
            for key in ("raw_token", "token", "access_token"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        raise RommApiError("invalid_pairing_response")

    async def get_platforms(
        self,
        server_url: str,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> list[dict[str, Any]]:
        """List all platforms configured on the RomM server."""
        url = f"{server_url.rstrip('/')}/api/platforms"
        data = await self._request_json("GET", url, headers=auth_headers, verify_ssl=verify_ssl)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []

    async def get_roms(
        self,
        server_url: str,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
        limit: int = _PAGE_LIMIT,
    ) -> list[dict[str, Any]]:
        """Fetch the full paginated ROM catalog with file details."""
        url = f"{server_url.rstrip('/')}/api/roms"
        all_roms: list[dict[str, Any]] = []
        offset = 0
        while True:
            params: dict[str, Any] = {
                "limit": limit,
                "offset": offset,
                "with_files": "true",
            }
            data = await self._request_json(
                "GET", url, headers=auth_headers, verify_ssl=verify_ssl, params=params,
            )
            if isinstance(data, list):
                items = [item for item in data if isinstance(item, dict)]
                all_roms.extend(items)
                if len(items) < limit:
                    break
                offset += len(items)
                continue
            if not isinstance(data, dict):
                break
            raw_items = data.get("items")
            items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
            all_roms.extend(items)
            total = int(data.get("total") or 0)
            offset += len(items)
            if not items or (total > 0 and offset >= total) or len(items) < limit:
                break
        return all_roms

    async def get_rom(
        self,
        server_url: str,
        rom_id: str | int,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> dict[str, Any]:
        """Fetch detailed metadata and files for a single ROM."""
        url = f"{server_url.rstrip('/')}/api/roms/{rom_id}"
        data = await self._request_json("GET", url, headers=auth_headers, verify_ssl=verify_ssl)
        return data if isinstance(data, dict) else {}

    async def get_firmware(
        self,
        server_url: str,
        platform_id: int,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> list[dict[str, Any]]:
        """List BIOS/firmware files registered on RomM for *platform_id*."""
        url = f"{server_url.rstrip('/')}/api/firmware"
        data = await self._request_json(
            "GET",
            url,
            headers=auth_headers,
            verify_ssl=verify_ssl,
            params={"platform_id": platform_id},
        )
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []

    async def get_saves(
        self,
        server_url: str,
        rom_id: str | int,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> list[dict[str, Any]]:
        """List cloud saves stored on RomM for *rom_id*."""
        url = f"{server_url.rstrip('/')}/api/saves"
        data = await self._request_json(
            "GET",
            url,
            headers=auth_headers,
            verify_ssl=verify_ssl,
            params={"rom_id": rom_id},
        )
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []

    @staticmethod
    async def _build_save_form(save_path: Path) -> aiohttp.FormData:
        payload_bytes = await asyncio.to_thread(save_path.read_bytes)
        form = aiohttp.FormData()
        form.add_field(
            "saveFile",
            payload_bytes,
            filename=save_path.name,
            content_type="application/octet-stream",
        )
        return form

    async def upload_save(
        self,
        server_url: str,
        rom_id: str | int,
        save_path: Path,
        *,
        emulator: str,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> dict[str, Any]:
        """Upload a local save file to RomM ``POST /api/saves``."""
        url = f"{server_url.rstrip('/')}/api/saves"
        params = {"rom_id": str(rom_id), "emulator": emulator, "overwrite": "true"}
        connector = aiohttp.TCPConnector(ssl=ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=60.0)
        headers = {"User-Agent": _UA, **auth_headers}
        form = await self._build_save_form(save_path)
        try:
            async with (
                aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
                session.post(url, params=params, headers=headers, data=form) as resp,
            ):
                if resp.status in (401, 403):
                    raise RommApiError("invalid_credentials", status=resp.status)
                if resp.status >= 400:
                    text = (await resp.text(errors="replace"))[:200]
                    raise RommApiError(f"HTTP {resp.status}: {text}", status=resp.status)
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else {}
        except RommApiError:
            raise
        except Exception as exc:
            raise RommApiError(f"upload_failed: {exc}") from exc

    async def download_to_file(
        self,
        url: str,
        dest: Path,
        *,
        auth_headers: dict[str, str],
        verify_ssl: bool = True,
    ) -> Path:
        """Download a firmware or save file atomically to *dest*."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        connector = aiohttp.TCPConnector(ssl=ssl_option(verify_ssl))
        timeout = aiohttp.ClientTimeout(total=120.0)
        headers = {"User-Agent": _UA, **auth_headers}
        try:
            async with (
                aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
                session.get(url, headers=headers) as resp,
            ):
                if resp.status >= 400:
                    raise RommApiError(f"HTTP {resp.status}", status=resp.status)
                with tmp.open("wb") as fh:
                    async for chunk in resp.content.iter_chunked(65536):
                        fh.write(chunk)
            tmp.replace(dest)
            return dest
        except Exception:
            if tmp.exists():
                tmp.unlink()
            raise
