"""Connection & credential persistence for RomM (pairing code, token, Basic)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from unifideck.core.types import AuthResult, Result

from .api import (
    RommApiClient,
    RommApiError,
    build_auth_headers,
    normalize_server_url,
)

logger = logging.getLogger(__name__)

STORE_NAME = "romm"
DEFAULT_CONFIG_FILE = "~/.local/share/unifideck/romm_config.json"


def load_romm_config(config_file: str = DEFAULT_CONFIG_FILE) -> dict[str, Any]:
    """Read persisted RomM connection settings without mutating disk."""
    path = Path(config_file).expanduser()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_romm_artwork_headers(config_file: str = DEFAULT_CONFIG_FILE) -> dict[str, str]:
    """Read optional RomM auth headers for ``ArtworkService`` cover fetches."""
    raw = load_romm_config(config_file)
    if not raw:
        return {}
    return build_auth_headers(
        api_token=str(raw.get("api_token") or ""),
        username=str(raw.get("username") or ""),
        password=str(raw.get("password") or ""),
    )


class RommAuth:
    """Manages RomM server connection and authentication state (mode 0600)."""

    def __init__(
        self,
        api: RommApiClient,
        *,
        config_file: str = DEFAULT_CONFIG_FILE,
    ) -> None:
        self._api = api
        self._config_path = Path(config_file).expanduser()
        self._cfg: dict[str, Any] = load_romm_config(config_file)

    def _save(self) -> None:
        try:
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            self._config_path.write_text(
                json.dumps(self._cfg, indent=2), encoding="utf-8",
            )
            self._config_path.chmod(0o600)
        except Exception:
            logger.exception("[RommAuth] Could not save config")

    def _clear(self) -> None:
        self._cfg = {}
        try:
            if self._config_path.exists():
                self._config_path.unlink()
        except Exception as exc:
            logger.warning("[RommAuth] Could not remove config: %s", exc)

    @property
    def server_url(self) -> str:
        return str(self._cfg.get("server_url") or "")

    @property
    def api_token(self) -> str:
        return str(self._cfg.get("api_token") or "")

    @property
    def username(self) -> str:
        return str(self._cfg.get("username") or "")

    @property
    def password(self) -> str:
        return str(self._cfg.get("password") or "")

    @property
    def verify_ssl(self) -> bool:
        return bool(self._cfg.get("verify_ssl", True))

    @property
    def server_version(self) -> str:
        return str(self._cfg.get("server_version") or "")

    def auth_headers(self) -> dict[str, str]:
        return build_auth_headers(
            api_token=self.api_token,
            username=self.username,
            password=self.password,
        )

    def is_authenticated(self) -> bool:
        return bool(self.server_url and (self.api_token or self.username))

    async def start_auth(
        self,
        *,
        server_url: str,
        auth_mode: str = "token",
        api_token: str = "",
        pairing_code: str = "",
        username: str = "",
        password: str = "",
        verify_ssl: bool = True,
    ) -> AuthResult:
        try:
            normalized = normalize_server_url(server_url)
        except ValueError as exc:
            return AuthResult(success=False, error=str(exc), store=STORE_NAME)

        try:
            hb = await self._api.get_heartbeat(normalized, verify_ssl=verify_ssl)
            version = str(((hb.get("SYSTEM") or {}).get("VERSION")) or "")
            token = api_token.strip()
            mode = (auth_mode or "token").strip().lower()
            if mode == "pairing" or (pairing_code.strip() and not token):
                token = await self._api.exchange_pairing_code(
                    normalized, pairing_code.strip(), verify_ssl=verify_ssl,
                )
            headers = build_auth_headers(
                api_token=token,
                username="" if token else username.strip(),
                password="" if token else password,
            )
            await self._api.get_platforms(
                normalized, auth_headers=headers, verify_ssl=verify_ssl,
            )
        except RommApiError as exc:
            code = "invalid_credentials" if exc.status in (401, 403) else str(exc)
            return AuthResult(success=False, error=code, store=STORE_NAME)

        self._cfg = {
            "server_url": normalized,
            "api_token": token,
            "username": "" if token else username.strip(),
            "password": "" if token else password,
            "verify_ssl": bool(verify_ssl),
            "server_version": version,
        }
        self._save()
        return AuthResult(
            success=True,
            action="authenticated",
            tokens_cached=bool(token),
            store=STORE_NAME,
            metadata={"server_url": normalized, "server_version": version},
        )

    async def logout(self) -> Result:
        self._clear()
        return Result(success=True, store=STORE_NAME)
