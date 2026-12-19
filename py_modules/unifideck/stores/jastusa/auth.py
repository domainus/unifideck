"""JAST USA JWT credential management (persisted owner-readable only).

Stores ``email``, ``access_token``, ``refresh_token``, and ``customer`` in
``~/.local/share/unifideck/jastusa_config.json`` (mode 0600). Plaintext
passwords are never persisted — expired JWTs are renewed via ``refresh_token``.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.parse
from pathlib import Path
from typing import Any

from unifideck.core.types import AuthResult, Result

from .api import JastUsaApiClient, JastUsaAuthError

logger = logging.getLogger(__name__)

STORE_NAME = "jastusa"
DEFAULT_CONFIG_FILE = "~/.local/share/unifideck/jastusa_config.json"


def decode_jwt_exp(token: str) -> float | None:
    """Decode the ``exp`` claim from a JWT string without verifying signature."""
    decoded = urllib.parse.unquote(token or "")
    segments = decoded.split(".")
    if len(segments) != 3:
        return None
    try:
        payload_b64 = segments[1] + "=" * ((4 - len(segments[1]) % 4) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        exp = claims.get("exp")
        return float(exp) if isinstance(exp, (int, float)) and exp > 0 else None
    except Exception:
        return None


class JastUsaAuth:
    """Handles JAST USA email/password sign-in and JWT token refresh."""

    def __init__(
        self,
        api: JastUsaApiClient,
        *,
        config_file: str = DEFAULT_CONFIG_FILE,
    ) -> None:
        self._api = api
        self._path = Path(config_file).expanduser()
        self._state: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._state = loaded
        except Exception as exc:
            logger.warning("[JastUsaAuth] Could not load config: %s", exc)
            self._state = {}

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
            self._path.chmod(0o600)
        except Exception:
            logger.exception("[JastUsaAuth] Could not save config")

    def _clear(self) -> None:
        self._state = {}
        try:
            if self._path.exists():
                self._path.unlink()
        except Exception as exc:
            logger.warning("[JastUsaAuth] Could not delete config: %s", exc)

    def _token_still_fresh(self, leeway_seconds: int = 60) -> bool:
        token = str(self._state.get("access_token") or "")
        if not token:
            return False
        exp = decode_jwt_exp(token)
        if exp is None:
            # Non-JWT or claim-less token: treat as valid until a 401 proves otherwise.
            return True
        return time.time() < (exp - leeway_seconds)

    def is_authenticated(self) -> bool:
        """True when either a fresh access token or a refresh token is saved."""
        if self._token_still_fresh():
            return True
        return bool(self._state.get("refresh_token"))

    async def get_access_token(self, *, force_refresh: bool = False) -> str | None:
        """Return a valid bearer token, refreshing via ``refresh_token`` if needed."""
        if not force_refresh and self._token_still_fresh():
            return str(self._state["access_token"])

        refresh_token = str(self._state.get("refresh_token") or "")
        if not refresh_token:
            return None

        try:
            refreshed = await self._api.refresh_access_token(refresh_token)
        except JastUsaAuthError:
            logger.warning("[JastUsaAuth] Refresh token rejected; re-login required")
            return None
        except Exception as exc:
            logger.warning("[JastUsaAuth] Token refresh failed: %s", exc)
            return None

        new_token = str(refreshed.get("token") or "")
        if not new_token:
            return None
        self._state["access_token"] = new_token
        if refreshed.get("refresh_token"):
            self._state["refresh_token"] = str(refreshed["refresh_token"])
        self._state["token_expiry"] = decode_jwt_exp(new_token) or 0
        self._save()
        return new_token

    async def start_auth(self, *, email: str, password: str) -> AuthResult:
        """Sign in with JAST USA email + password and persist tokens."""
        clean_email = (email or "").strip()
        if not clean_email or "@" not in clean_email:
            return AuthResult(
                success=False, error="invalid_email", store=STORE_NAME,
            )
        if not password:
            return AuthResult(
                success=False, error="password_required", store=STORE_NAME,
            )
        try:
            data = await self._api.authenticate(clean_email, password, remember_me=True)
        except JastUsaAuthError:
            return AuthResult(
                success=False, error="invalid_credentials", store=STORE_NAME,
            )
        except Exception as exc:
            logger.warning("[JastUsaAuth] Login failed: %s", exc)
            return AuthResult(
                success=False, error=str(exc), store=STORE_NAME,
            )

        token = str(data.get("token") or "")
        self._state = {
            "email": clean_email,
            "customer": str(data.get("customer") or ""),
            "access_token": token,
            "refresh_token": str(data.get("refresh_token") or ""),
            "token_expiry": decode_jwt_exp(token) or 0,
        }
        self._save()
        return AuthResult(
            success=True,
            action="authenticated",
            tokens_cached=True,
            store=STORE_NAME,
        )

    async def logout(self) -> Result:
        """Delete stored JAST USA tokens."""
        self._clear()
        return Result(success=True, store=STORE_NAME)
