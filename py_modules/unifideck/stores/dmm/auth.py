"""FANZA / DMM sign-in through Unifideck's shared Edge auth window.

Captures BOTH halves of a user's DMM / FANZA account in one browser flow:
1. Requests a DMM Game Player v5 OAuth URL (falling back to
   ``accounts.dmm.co.jp`` if DGP is geo-restricted or unreachable).
2. When the browser hits ``webdgp-gameplayer.games.dmm.com/login/success?code=...``,
   the steering task immediately exchanges ``code`` for a DGP v5
   ``access_token``, saves it to ``dmm_session.json``, and steers the tab to
   ``https://www.dmm.co.jp/dc/-/mylibrary/``.
3. Once the tab is authorized on ``www.dmm.co.jp`` (``mylibraries`` returns
   ``error_code === 0``), ``ContentCapture`` grabs the browser's DMM/FANZA
   cookies via CDP ``Network.getCookies`` and persists them alongside the DGP
   token.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

from unifideck.auth.browser_types import ContentCapture
from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.auth.redirect_intercept import serve_callback_locally
from unifideck.core.types import AuthResult, Events, Result
from unifideck.event_bus.event_bus import EventBus
from unifideck.security import audit_auth_flow
from unifideck.stores.shared.browser_auth_rebuild import logout_browser_session_auth

from .dgp_api import DGP_LOGIN_SUCCESS_URL, DmmDgpApiClient
from .session import (
    DMM_REGION_COOKIES,
    DMM_REGION_DOMAINS,
    DmmSessionStore,
    filter_dmm_cookies,
)
from .web_api import DOUJIN_LIBRARY_PAGE, DmmWebApiClient

logger = logging.getLogger(__name__)

STORE = "dmm"
WEB_LOGIN_URL = "https://accounts.dmm.co.jp/service/login/password"
AUTH_URL_FILE = "~/.local/share/unifideck/dmm_auth_url.txt"

_AUTH_CHECK_JS = (
    "(async () => {"
    " try {"
    "  const r = await fetch("
    "   '/dc/doujin/api/mylibraries/?page=1&sort=purchasedate_desc&genre=all&limit=1',"
    "   {credentials: 'include', headers: {'X-Requested-With': 'XMLHttpRequest'}}"
    "  );"
    "  if (!r.ok) return '';"
    "  const d = await r.json();"
    "  return (d && (d.error_code === 0 || d.error_code === '0')) ? 'authorized:dmm' : '';"
    " } catch { return ''; }"
    "})()"
)

SESSION_CAPTURE = ContentCapture(
    trigger_url="www.dmm.co.jp",
    regex=r"^authorized:(\S+)$",
    expression=_AUTH_CHECK_JS,
    await_promise=True,
    cookie_urls=(
        "https://www.dmm.co.jp/",
        "https://dlsoft.dmm.co.jp/",
        "https://accounts.dmm.co.jp/",
        "https://www.dmm.com/",
        "https://accounts.dmm.com/",
    ),
)

_LOGIN_PATH_MARKERS = ("/service/login", "/service/oauth", "/age_check/")
_STEER_POLL_S = 1.5
_STEER_MAX = 4
_STEER_DEADLINE_S = 600.0


def dmm_browser_region_cookies() -> list[dict[str, Any]]:
    """Region-pass cookies to plant in the shared sign-in browser."""
    return [
        {
            "name": name,
            "value": value,
            "domain": domain,
            "path": "/",
            "secure": True,
        }
        for domain in DMM_REGION_DOMAINS
        for name, value in DMM_REGION_COOKIES
    ]


def extract_dgp_callback_code(url: str) -> str | None:
    """Return ``code`` when *url* is the DGP ``login/success`` redirect."""
    parsed = urlparse(url)
    target = urlparse(DGP_LOGIN_SUCCESS_URL)
    if parsed.hostname != target.hostname or parsed.path != target.path:
        return None
    codes = parse_qs(parsed.query).get("code")
    return codes[0].strip() if codes and codes[0].strip() else None


def _is_region_notice(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.hostname, parsed.path.rstrip("/")) in {
        ("support.fanza.jp", "/accounts/article/45804"),
        ("special.fanza.jp", "/not-available-in-your-region"),
    }


def should_steer_to_library(url: str) -> bool:
    """True when the user finished web login and can be steered to My Library."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https":
        return False
    if host not in {"www.dmm.co.jp", "accounts.dmm.co.jp", "www.dmm.com", "accounts.dmm.com"}:
        return False
    path = parsed.path.lower()
    if any(marker in path for marker in _LOGIN_PATH_MARKERS):
        return False
    return not (host == "www.dmm.co.jp" and path.startswith("/dc/-/mylibrary"))


class DmmAuthFlow:
    """Unified Edge sign-in → DGP v5 OAuth + FANZA/DMM web cookie capture."""

    def __init__(
        self,
        bus: EventBus,
        orchestrator: AuthOrchestrator,
        session_store: DmmSessionStore,
        web_api: DmmWebApiClient,
        dgp_api: DmmDgpApiClient,
        edge: Callable[[], Any],
    ) -> None:
        self._bus = bus
        self._orch = orchestrator
        self._sessions = session_store
        self._web_api = web_api
        self._dgp_api = dgp_api
        self._edge = edge
        self._steer_task: asyncio.Task[None] | None = None

    @audit_auth_flow(store=STORE, method="oauth_cli")
    async def start_auth(self) -> AuthResult:
        """Reuse a valid saved session, or open the Edge sign-in window."""
        if self._sessions.has_web_session() and await self._web_api.validate_session():
            logger.info("[dmm] saved session still valid; skipping sign-in")
            await self._bus.emit(Events.STORE_AUTH_COMPLETE, store=STORE)
            return AuthResult(success=True, store=STORE, tokens_cached=True)

        result = await self._orch.run_flow(
            get_url=self._resolve_start_url,
            allowed_uris=[],
            exchange_code=self._exchange_cookies,
            background=True,
            write_url_file=AUTH_URL_FILE,
            content=SESSION_CAPTURE,
        )
        if result.success:
            self._start_steering(resume_web=result.url == DOUJIN_LIBRARY_PAGE)
        return result

    async def logout(self) -> Result:
        """Cancel any active sign-in flow and delete saved DMM/FANZA credentials."""
        return logout_browser_session_auth(
            self._stop_steering, self._orch, self._sessions, STORE,
        )

    async def _resolve_start_url(self) -> str:
        """Resume the web step when Game Player is already authenticated."""
        if self._sessions.has_dgp_session() and await self._dgp_api.validate_token():
            return DOUJIN_LIBRARY_PAGE
        try:
            url = await self._dgp_api.get_login_url()
            logger.info("[dmm] starting unified sign-in via DGP OAuth URL")
            return url
        except Exception as exc:
            logger.info(
                "[dmm] DGP OAuth URL unavailable (%s); falling back to FANZA web login",
                exc,
            )
            return WEB_LOGIN_URL

    async def _exchange_cookies(self, captured_json: str) -> AuthResult:
        """Validate captured CDP cookies against FANZA Doujin API and persist."""
        self._stop_steering()
        try:
            raw_cookies = json.loads(captured_json)
        except ValueError:
            return AuthResult(
                success=False, error="dmm_invalid_cookie_payload", store=STORE,
            )
        if not isinstance(raw_cookies, list):
            return AuthResult(
                success=False, error="dmm_invalid_cookie_payload", store=STORE,
            )

        filtered = filter_dmm_cookies(raw_cookies)
        if not filtered:
            return AuthResult(
                success=False, error="dmm_no_session_cookies", store=STORE,
            )

        valid = await self._web_api.validate_session(override_cookies=filtered)
        if not valid:
            return AuthResult(
                success=False, error="dmm_session_validation_failed", store=STORE,
            )

        self._sessions.save(cookies=filtered)
        logger.info(
            "[dmm] signed in (web=True, dgp=%s)", self._sessions.has_dgp_session(),
        )
        return AuthResult(success=True, store=STORE, tokens_cached=True)

    async def _handle_dgp_callback(self, code: str) -> bool:
        try:
            token = await self._dgp_api.exchange_code(code)
        except Exception as exc:
            logger.warning("[dmm] DGP OAuth code exchange failed: %s", exc)
            return False
        self._sessions.save(dgp_access_token=token)
        logger.info("[dmm] captured DMM Game Player v5 access token")
        return True

    async def _steer_loop(self, resume_web: bool = False) -> None:
        edge = self._edge()
        if edge is None:
            return
        if resume_web:
            await self._watch_pages(edge, dgp_captured=True)
            return
        # DGP's success page opens dmmgameplayer: via the desktop portal.
        guard = asyncio.create_task(serve_callback_locally(edge.cdp_port, DGP_LOGIN_SUCCESS_URL))
        try:
            await self._watch_pages(edge)
        finally:
            guard.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await guard

    @staticmethod
    async def _page_urls(edge: Any) -> list[str]:
        targets = await asyncio.to_thread(edge.list_targets)
        return [str(t.get("url") or "") for t in targets if t.get("type") == "page"]

    async def _retry_region_page(self, edge: Any, steered: int) -> tuple[int, bool]:
        await self._seed_region_cookies(edge)
        if await edge.navigate_tab(DOUJIN_LIBRARY_PAGE):
            return steered + 1, True
        return steered, False

    async def _handle_region_notice(
        self, edge: Any, dgp_captured: bool, state: dict[str, Any],
    ) -> bool:
        if state["region_retried"]:
            await self._finish_without_web(dgp_captured, True)
            return False
        state["region_retried"] = True
        state["steered"], handled = await self._retry_region_page(edge, state["steered"])
        if handled:
            return True
        await self._finish_without_web(dgp_captured, True)
        return False

    @staticmethod
    def _empty_window_closed(
        urls: list[str], state: dict[str, Any], dgp_captured: bool,
    ) -> bool:
        # Edge can briefly have no page targets during navigation.
        state["saw_page"] = state["saw_page"] or bool(urls)
        state["empty_polls"] = 0 if urls else state["empty_polls"] + 1
        return bool(dgp_captured and state["saw_page"] and state["empty_polls"] >= 3)

    async def _watch_pages(self, edge: Any, dgp_captured: bool = False) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STEER_DEADLINE_S
        state: dict[str, Any] = {
            "steered": 0, "region_retried": False, "saw_page": False, "empty_polls": 0,
        }

        while loop.time() < deadline:
            await asyncio.sleep(_STEER_POLL_S)
            urls = await self._page_urls(edge)
            if not self._orch.is_running:
                return
            if self._empty_window_closed(urls, state, dgp_captured):
                await self._finish_without_web(dgp_captured, False)
                return
            if any(_is_region_notice(url) for url in urls):
                if await self._handle_region_notice(edge, dgp_captured, state):
                    continue
                return
            if state["steered"] < _STEER_MAX:
                state["steered"], dgp_captured = await self._steer_once(
                    edge, urls, state["steered"], dgp_captured,
                )

    async def _finish_without_web(self, dgp_captured: bool, blocked: bool) -> None:
        # Stop the cookie monitor before it can overwrite DGP success with a timeout.
        if not self._orch.cancel_background():
            return
        if dgp_captured:
            await self._bus.emit(Events.STORE_AUTH_COMPLETE, store=STORE)
        else:
            await self._bus.emit(Events.STORE_AUTH_FAILED, store=STORE, error="region_unavailable")
        if blocked and dgp_captured:
            await self._bus.emit(
                Events.LAUNCHER_STAGE, store=STORE, severity="warning",
                i18n_title_key="toasts.header.dmm", i18n_key="toasts.dmm.regionBlocked",
                duration_ms=12000,
            )

    async def _seed_region_cookies(self, edge: Any) -> bool:
        """Plant the region-pass cookies in the sign-in browser when supported."""
        setter = getattr(edge, "set_cookies", None)
        if setter is None:
            return False
        try:
            outcome = setter(dmm_browser_region_cookies())
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return outcome is not False
        except Exception as exc:
            logger.debug("[dmm] browser region cookie seed failed: %s", exc)
            return False

    async def _steer_once(
        self, edge: Any, urls: list[str], steered: int, dgp_captured: bool,
    ) -> tuple[int, bool]:
        with contextlib.suppress(Exception):
            if not dgp_captured:
                for url in urls:
                    code = extract_dgp_callback_code(url)
                    if not code:
                        continue
                    dgp_captured = await self._handle_dgp_callback(code)
                    await self._seed_region_cookies(edge)
                    if await edge.navigate_tab(DOUJIN_LIBRARY_PAGE):
                        steered += 1
                    return steered, dgp_captured

            if any(should_steer_to_library(u) for u in urls):
                logger.info("[dmm] navigating signed-in tab to %s", DOUJIN_LIBRARY_PAGE)
                await self._seed_region_cookies(edge)
                if await edge.navigate_tab(DOUJIN_LIBRARY_PAGE):
                    steered += 1
        return steered, dgp_captured

    def _start_steering(self, *, resume_web: bool) -> None:
        self._stop_steering()
        self._steer_task = asyncio.create_task(
            self._steer_loop(resume_web), name="dmm-auth-steer",
        )

    def _stop_steering(self) -> None:
        if self._steer_task is not None and not self._steer_task.done():
            self._steer_task.cancel()
        self._steer_task = None
