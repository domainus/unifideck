"""DLsite sign-in through Unifideck's shared Edge auth window.

DLsite uses Cloudflare Turnstile + optional 2FA on ``login.dlsite.com``, so
sign-in runs inside the real browser window:
1. Open ``https://www.dlsite.com/home/login/=/skip_register/1``.
2. Once login finishes and lands back on ``www.dlsite.com`` (outside the login
   routes), a lightweight steering task navigates the tab to
   ``https://play.dlsite.com/`` so Play session cookies are initialized.
3. ``ContentCapture`` confirms ``play.dlsite.com/api/authorize`` returns a
   non-empty ``customer_id`` and captures the browser's DLsite cookies
   (including ``HttpOnly``) via CDP ``Network.getCookies``.
4. ``_exchange_cookies`` validates the cookies against Play v4 and persists
   them (mode 0600) in ``dlsite_session.json``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from unifideck.auth.browser_types import ContentCapture
from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.core.types import AuthResult, Events, Result
from unifideck.event_bus.event_bus import EventBus
from unifideck.security import audit_auth_flow
from unifideck.stores.shared.ardia import cli_path
from unifideck.stores.shared.browser_auth_rebuild import (
    logout_browser_session_auth,
    steer_auth_tab,
)

from . import ardia
from .api import DlsiteApiClient, DlsiteSessionStore, filter_cdp_cookies, parse_customer_id

logger = logging.getLogger(__name__)

STORE = "dlsite"
LOGIN_URL = "https://www.dlsite.com/home/login/=/skip_register/1"
PLAY_URL = "https://play.dlsite.com/"
AUTH_URL_FILE = "~/.local/share/unifideck/dlsite_auth_url.txt"

_AUTH_CHECK_JS = (
    "(async () => {"
    " try {"
    "  const r = await fetch('/api/authorize', {credentials: 'include'});"
    "  if (!r.ok) return '';"
    "  const d = await r.json();"
    "  const id = d && d.customer_id;"
    "  return (id && String(id) !== '0') ? 'authorized:' + String(id) : '';"
    " } catch { return ''; }"
    "})()"
)

SESSION_CAPTURE = ContentCapture(
    trigger_url="play.dlsite.com",
    regex=r"^authorized:(\S+)$",
    expression=_AUTH_CHECK_JS,
    await_promise=True,
    cookie_urls=("https://www.dlsite.com/", "https://play.dlsite.com/"),
)

_LOGIN_SEGMENTS = frozenset({"login", "regist"})
_STEER_POLL_S = 2.0
_STEER_MAX = 3
_STEER_DEADLINE_S = 600.0


def should_steer_to_play(url: str) -> bool:
    """True when the tab landed back on ``www.dlsite.com`` after signing in."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "www.dlsite.com":
        return False
    segments = {seg for seg in parsed.path.lower().split("/") if seg}
    return segments.isdisjoint(_LOGIN_SEGMENTS)


class DlsiteAuthFlow:
    """Edge sign-in → CDP cookie capture → Play v4 validation."""

    def __init__(
        self,
        bus: EventBus,
        orchestrator: AuthOrchestrator,
        session_store: DlsiteSessionStore,
        api: DlsiteApiClient,
        edge: Callable[[], Any],
    ) -> None:
        self._bus = bus
        self._orch = orchestrator
        self._sessions = session_store
        self._api = api
        self._edge = edge
        self._desktop_task: asyncio.Task[None] | None = None
        self._steer_task: asyncio.Task[None] | None = None

    @audit_auth_flow(store=STORE, method="oauth_cli")
    async def start_auth(self) -> AuthResult:
        """Reuse a still-valid saved session, else open the Edge sign-in flow."""
        if self._sessions.cookies:
            cid = await self._api.validate_session()
            if cid:
                logger.info("[dlsite] saved session still valid; skipping sign-in")
                await self._bus.emit(Events.STORE_AUTH_COMPLETE, store=STORE)
                return AuthResult(success=True, store=STORE, tokens_cached=True)
            logger.info("[dlsite] saved session expired; starting fresh sign-in")

        return await self._begin_sign_in()

    async def _begin_sign_in(self) -> AuthResult:
        await self.cancel_desktop()
        if not await asyncio.to_thread(cli_path):
            return await self._start_browser()
        self._orch.cancel_background()
        self._stop_steering()
        await self._bus.emit(Events.STORE_AUTH_STARTED, store=STORE)
        self._desktop_task = asyncio.create_task(self._desktop_sign_in())
        return AuthResult(success=True, store=STORE, metadata={"pending": True, "browser_managed": True})

    async def cancel_desktop(self) -> None:
        task, self._desktop_task = self._desktop_task, None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _desktop_sign_in(self) -> None:
        try:
            reply = await ardia.query("verify")
            if isinstance(reply, dict) and reply.get("cancelled"):
                await self._bus.emit(Events.STORE_AUTH_FAILED, store=STORE, error="cancelled")
                return
            account = parse_customer_id(reply)
            if account:
                self._sessions.use_ardia(account)
                await self._bus.emit(Events.STORE_AUTH_COMPLETE, store=STORE)
                return
            if await self._launch_browser():
                return
        except Exception as exc:
            logger.warning("[dlsite] Browser handoff failed (%s)", type(exc).__name__)
        await self._bus.emit(Events.STORE_AUTH_FAILED, store=STORE, error="browser_launch_failed")

    async def _launch_browser(self) -> bool:
        result = await self._start_browser()
        if not result.success:
            return False
        try:
            if await asyncio.to_thread(self._edge().launch_auth, LOGIN_URL):
                return True
        except Exception as exc:
            logger.warning("[dlsite] Launch failed (%s)", type(exc).__name__)
        self._orch.cancel_background()
        self._stop_steering()
        return False

    async def prepare_download(self) -> bool:
        """The native downloader needs its own verified session for this account."""
        if not self._sessions.uses_ardia:
            return True
        if not await self._launch_browser():
            return False
        await self._orch.wait_for_completion()
        return bool(self._sessions.cookies)

    async def _start_browser(self) -> AuthResult:
        result = await self._orch.run_flow(
            get_url=self._login_url,
            allowed_uris=[],
            exchange_code=self._exchange_cookies,
            background=True,
            write_url_file=AUTH_URL_FILE,
            content=SESSION_CAPTURE,
        )
        if result.success:
            self._start_steering()
        return result

    async def logout(self) -> Result:
        """Cancel any active sign-in flow and delete saved DLsite cookies."""
        await self.cancel_desktop()
        return logout_browser_session_auth(
            self._stop_steering, self._orch, self._sessions, STORE,
        )

    async def _login_url(self) -> str:
        return LOGIN_URL

    async def _exchange_cookies(self, captured_json: str) -> AuthResult:
        """Validate captured CDP cookies against Play v4 and persist them."""
        self._stop_steering()
        try:
            raw_cookies = json.loads(captured_json)
        except ValueError:
            return AuthResult(
                success=False, error="dlsite_invalid_cookie_payload", store=STORE,
            )
        if not isinstance(raw_cookies, list):
            return AuthResult(
                success=False, error="dlsite_invalid_cookie_payload", store=STORE,
            )

        filtered = filter_cdp_cookies(raw_cookies)
        if not filtered:
            return AuthResult(
                success=False, error="dlsite_no_session_cookies", store=STORE,
            )

        customer_id = await self._api.validate_session(override_cookies=filtered)
        if not customer_id:
            return AuthResult(
                success=False, error="dlsite_session_validation_failed", store=STORE,
            )

        if self._sessions.uses_ardia and customer_id != self._sessions.customer_id:
            return AuthResult(success=False, store=STORE, error="dlsite_account_mismatch")
        self._sessions.save(filtered, customer_id)
        logger.info("[dlsite] signed in (customer_id=%s)", customer_id)
        return AuthResult(success=True, store=STORE, tokens_cached=True)

    def _start_steering(self) -> None:
        self._stop_steering()
        self._steer_task = asyncio.create_task(
            steer_auth_tab(
                self._edge,
                should_steer_to_play,
                PLAY_URL,
                log_prefix="[dlsite]",
                poll_seconds=_STEER_POLL_S,
                max_steers=_STEER_MAX,
                deadline_seconds=_STEER_DEADLINE_S,
                is_active=lambda: bool(getattr(self._orch, "is_running", True)),
            ),
            name="dlsite-auth-steer",
        )

    def _stop_steering(self) -> None:
        if self._steer_task is not None and not self._steer_task.done():
            self._steer_task.cancel()
        self._steer_task = None
