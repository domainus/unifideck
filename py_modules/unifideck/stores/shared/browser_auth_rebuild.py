"""The post-injection auth rebuild, shared by the browser-auth stores.

py_modules/unifideck/stores/shared/browser_auth_rebuild.py

Auto-discovery builds every store before the service container exists, so a
store that authenticates through the CDP browser flow is constructed with
``browser_monitor=None`` and cannot build its auth flow yet.
``services/bootstrap/store_injector`` fills ``_browser_monitor`` afterwards
and then looks up ``_rebuild_auth_after_injection`` **by name** on the
instance, calling it if it exists.

Epic, GOG, Amazon and Microsoft each wrote that method out. Normalised, the
four were statement-for-statement identical apart from a store-name literal,
a log prefix, the auth-flow constructor, and one extra call in GOG's copy
(audit §3.4). This is the single body; the four differences are the two hooks
below.

**Ubisoft implements the same injector hook with a genuinely different body**
and is deliberately not a consumer of this mixin. It has no browser monitor —
it signs in through the vendor client in its own prefix — and uses the hook
to propagate the just-injected shortcut service into its auth facade. The
audit counted it as a fifth copy of this method; it is not one.

It also owns the sign-in start those stores shared (Epic, GOG, Amazon, itch,
EA): :meth:`_start_browser_sign_in` checks the sign-in browser and opens the
window. A store declares nothing for it; the clean session each sign-in needs is
the orchestrator's job (``auth/sign_in_cookies``). Microsoft keeps its own
start (three sign-in flows).

**Applied to the browser-auth stores, never to** :class:`StoreBase`. The injector's
only test for "does this store need an auth rebuild" is whether the attribute
exists, so putting it on the base class would start calling it for Battle.net
and Ubisoft too.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.core.types import AuthResult, Events, Result

if TYPE_CHECKING:
    from unifideck.core.types import StoreInfo
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)


def logout_browser_session_auth(
    stop_steering: Any,
    orchestrator: AuthOrchestrator,
    sessions: Any,
    store_name: str,
) -> Result:
    """Cancel steering + background auth and wipe persisted browser cookies."""
    stop_steering()
    orchestrator.cancel_background()
    sessions.clear()
    return Result(success=True, store=store_name)


class BrowserAuthRebuildMixin:
    """Rebuilds a CDP-browser auth flow once the monitor has been injected.

    Consumers must set ``self._auth = None`` before this can run, and list
    the mixin **first** in their bases so it wins the MRO over
    :class:`StoreBase`.
    """

    # Provided by StoreBase / the concrete store. Declared for mypy only —
    # the mixin never assigns them.
    _bus: EventBus
    _auth: Any
    store_info: StoreInfo

    async def _start_browser_sign_in(self) -> AuthResult:
        """Open this store's sign-in window.

        ``edge_not_installed`` lets the frontend offer the browser install
        instead of the launcher failing later.
        """
        store = self.store_info.name
        self._rebuild_auth_after_injection()
        if self._auth is None:
            return AuthResult(success=False, error="auth_not_configured", store=store)
        edge = getattr(self, "_edge", None)
        if edge is None or not edge.is_installed:
            logger.info("[%s] sign-in browser not installed; prompting the user", type(self).__name__)
            return AuthResult(success=False, error="edge_not_installed", store=store)
        return cast("AuthResult", await self._auth.start_auth())

    def _rebuild_auth_after_injection(self) -> None:
        """(Re-)build this store's auth flow once a browser monitor is set.

        Idempotent: the injector may call it more than once, and a flow that
        is already built is left alone.
        """
        if self._auth is not None:
            return
        monitor = getattr(self, "_browser_monitor", None)
        if monitor is None:
            logger.debug(
                "[%s] no browser_monitor; auth disabled",
                type(self).__name__,
            )
            return
        orchestrator = AuthOrchestrator(
            bus=self._bus,
            browser_monitor=monitor,
            # Was a hardcoded literal in all four copies. ``StoreInfo.name``
            # is the same string and is already machine-checked against the
            # store's directory name (validate_architecture check 3).
            store_name=self.store_info.name,
        )
        self._auth = self._build_auth_flow(orchestrator)
        self._after_auth_flow_built()
        logger.info("[%s] auth flow wired", type(self).__name__)

    def _build_auth_flow(self, orchestrator: AuthOrchestrator) -> Any:
        """Construct this store's auth flow around *orchestrator*.

        The one genuinely per-store part: each flow takes different
        collaborators (a CLI path, a token manager, success markers, …).
        """
        raise NotImplementedError

    def _after_auth_flow_built(self) -> None:
        """Optional follow-up once ``_auth`` exists. Default: nothing.

        Only GOG needs it — its gogdl-driven submodules capture the token
        manager, which the auth flow may have refreshed, so they are rebuilt
        here. Without this the store keeps an empty ``_gogdl_bin``,
        ``is_available`` refuses, and every install dies at spawn.
        """


class BrowserSessionStoreMixin(BrowserAuthRebuildMixin):
    """Shared auth lifecycle for cookie-backed browser stores (DLsite, DMM)."""

    _sessions: Any
    _session_expired_notified: bool

    async def is_available(self) -> bool:
        """True when a persisted session exists on disk."""
        return bool(self._sessions.has_session())

    async def _notify_session_expired(self) -> None:
        """Emit a one-shot warning toast when saved session cookies expire."""
        if self._session_expired_notified:
            return
        self._session_expired_notified = True
        store = self.store_info.name
        await self._bus.emit(
            Events.LAUNCHER_STAGE,
            severity="warning",
            i18n_title_key=f"toasts.header.{store}",
            i18n_key=f"toasts.{store}.sessionExpired",
            duration_ms=12000,
            store=store,
        )

    async def start_auth(self, **kwargs: Any) -> AuthResult:
        """Open the shared Edge window to sign in to this store."""
        del kwargs
        self._session_expired_notified = False
        return await self._start_browser_sign_in()

    async def complete_auth(self, **kwargs: Any) -> AuthResult:
        """Browser-monitored stores complete asynchronously via CDP."""
        del kwargs
        store = self.store_info.name
        if self._sessions.has_session():
            return AuthResult(
                success=True,
                action="authenticated",
                tokens_cached=True,
                store=store,
            )
        return AuthResult(
            success=False,
            error="Not authenticated — sign in via browser first",
            store=store,
        )

    async def logout(self) -> Result:
        """Cancel any active auth flow and wipe saved session credentials."""
        if self._auth is not None:
            return cast("Result", await self._auth.logout())
        self._sessions.clear()
        return Result(success=True, store=self.store_info.name)

    async def shutdown(self) -> None:
        if self._auth is not None:
            self._auth._stop_steering()


async def steer_auth_tab(
    edge_getter: Any,
    should_steer: Any,
    target_url: str,
    *,
    log_prefix: str,
    poll_seconds: float = 2.0,
    max_steers: int = 3,
    max_failures: int = 10,
    deadline_seconds: float = 600.0,
    is_active: Any | None = None,
) -> None:
    """Poll CDP tabs and redirect a signed-in landing page to *target_url*."""
    import asyncio
    import contextlib

    loop = asyncio.get_running_loop()
    deadline = loop.time() + deadline_seconds
    steered = 0
    failures = 0
    while steered < max_steers and failures < max_failures and loop.time() < deadline:
        await asyncio.sleep(poll_seconds)
        if is_active is not None and not is_active():
            return
        edge = edge_getter()
        if edge is None:
            return
        with contextlib.suppress(Exception):
            targets = await asyncio.to_thread(edge.list_targets)
            pages = [t for t in targets if t.get("type") == "page"]
            if any(should_steer(str(p.get("url") or "")) for p in pages):
                logger.info("%s navigating signed-in tab to %s", log_prefix, target_url)
                if await edge.navigate_tab(target_url):
                    steered += 1
                else:
                    failures += 1
