"""Connection state and optional Bearer-token persistence for Self-Hosted Store.

Persists ``server_url``, optional ``api_token``, ``verify_ssl``, and the
server-reported ``store_name`` in ``~/.local/share/unifideck/selfhosted_config.json``
(mode ``0600``).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from unifideck.core.types import AuthResult, Result

from .api import (
    SelfHostedApiClient,
    SelfHostedApiError,
    build_auth_headers,
    normalize_server_url,
)

logger = logging.getLogger(__name__)

STORE_NAME = "selfhosted"
DEFAULT_CONFIG_FILE = "~/.local/share/unifideck/selfhosted_config.json"


def load_selfhosted_artwork_headers(config_file: str = DEFAULT_CONFIG_FILE) -> dict[str, str]:
    """Read optional Bearer auth headers for Self-Hosted artwork fetches.

    Kept as a lightweight helper so ``ArtworkService`` can authenticate
    against token-protected self-hosted stores without ever writing the API
    token into ``Game.metadata`` or library caches.
    """
    path = Path(config_file).expanduser()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    token = str(raw.get("api_token") or "").strip()
    return build_auth_headers(token) if token else {}


class SelfHostedAuth:
    """Manages connection settings for a self-hosted Unifideck store."""

    def __init__(
        self,
        api: SelfHostedApiClient,
        *,
        config_file: str = DEFAULT_CONFIG_FILE,
    ) -> None:
        self._api = api
        self._config_path = Path(config_file).expanduser()
        self._cfg: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self._config_path.is_file():
                data = json.loads(self._config_path.read_text(encoding="utf-8"))
                self._cfg = data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.warning("[SelfHostedAuth] Could not read config: %s", exc)
            self._cfg = {}

    def _save(self) -> None:
        try:
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            self._config_path.write_text(
                json.dumps(self._cfg, indent=2), encoding="utf-8",
            )
            self._config_path.chmod(0o600)
        except Exception:
            logger.exception("[SelfHostedAuth] Could not save config")

    def _clear(self) -> None:
        self._cfg = {}
        try:
            if self._config_path.exists():
                self._config_path.unlink()
        except Exception as exc:
            logger.warning("[SelfHostedAuth] Could not remove config: %s", exc)

    @property
    def server_url(self) -> str:
        return str(self._cfg.get("server_url") or "")

    @property
    def api_token(self) -> str:
        return str(self._cfg.get("api_token") or "")

    @property
    def verify_ssl(self) -> bool:
        return bool(self._cfg.get("verify_ssl", True))

    @property
    def store_name(self) -> str:
        return str(self._cfg.get("store_name") or "Self-Hosted")

    def is_authenticated(self) -> bool:
        return bool(self.server_url)

    async def start_auth(
        self,
        *,
        server_url: str,
        api_token: str = "",
        verify_ssl: bool = True,
    ) -> AuthResult:
        try:
            normalized = normalize_server_url(server_url)
        except ValueError as exc:
            return AuthResult(success=False, error=str(exc), store=STORE_NAME)

        try:
            info = await self._api.get_info(
                normalized, api_token=api_token, verify_ssl=verify_ssl,
            )
        except SelfHostedApiError as exc:
            code = "invalid_credentials" if exc.status in (401, 403) else str(exc)
            return AuthResult(success=False, error=code, store=STORE_NAME)

        self._cfg = {
            "server_url": normalized,
            "api_token": api_token.strip(),
            "verify_ssl": bool(verify_ssl),
            "store_name": str(info.get("store_name") or "Self-Hosted"),
        }
        self._save()
        return AuthResult(
            success=True,
            action="authenticated",
            tokens_cached=bool(api_token.strip()),
            store=STORE_NAME,
            metadata={"server_url": normalized, "store_name": self.store_name},
        )

    async def logout(self) -> Result:
        self._clear()
        return Result(success=True, store=STORE_NAME)
