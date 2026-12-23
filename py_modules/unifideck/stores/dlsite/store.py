"""DLsite store — Layer-4 ``StoreBase`` implementation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.core.types import (
    AuthResult,
    Events,
    Game,
    InstallResult,
    Result,
    StoreInfo,
)
from unifideck.stores.shared.browser_auth_rebuild import BrowserAuthRebuildMixin
from unifideck.stores.shared.http_download import ProgressCallback
from unifideck.stores.shared.install_markers import ArchiveStoreMixin
from unifideck.stores.shared.store_base import StoreBase

from .api import (
    DEFAULT_SESSION_FILE,
    DlsiteApiClient,
    DlsiteAuthError,
    DlsiteSessionStore,
)
from .auth import DlsiteAuthFlow
from .install import DlsiteInstaller
from .library import DlsiteLibraryReader, dlsite_work_revision

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)

STORE_NAME = "dlsite"
_DEFAULT_INSTALL_ROOT = "~/Games/DLsite"
_DEFAULT_DOWNLOAD_DIR = "~/.local/share/unifideck/dlsite_downloads"


class DlsiteStore(BrowserAuthRebuildMixin, ArchiveStoreMixin, StoreBase):
    """DLsite connector — browser cookie sign-in, Play v4 library, v3 downloads."""

    store_info = StoreInfo(
        name="dlsite",
        display_name="DLsite",
        auth_method="oauth_cli",
        icon_asset="dlsite.png",
        supports_install=True,
    )

    def __init__(
        self,
        bus: EventBus,
        cache: CacheManager,
        plugin_dir: str | None = None,
        config: ConfigManager | None = None,
    ) -> None:
        """Initialise the DLsite store connector."""
        super().__init__(bus, cache, plugin_dir, config)
        cfg = (config.get("stores.dlsite") if config else None) or {}
        self._browser_monitor: Any = None
        self._edge: Any = None
        self._auth: DlsiteAuthFlow | None = None
        self._session_expired_notified = False

        self._sessions = DlsiteSessionStore(
            session_file=cfg.get("session_file", DEFAULT_SESSION_FILE),
        )
        self._api = DlsiteApiClient(self._sessions)
        self._library_reader = DlsiteLibraryReader(
            api=self._api,
            installed_loader=self._installed_map,
        )
        self._installer: DlsiteInstaller = DlsiteInstaller(
            api=self._api,
            default_install_root=cfg.get("default_install_root", _DEFAULT_INSTALL_ROOT),
            download_dir=cfg.get("download_dir", _DEFAULT_DOWNLOAD_DIR),
            work_lookup=self._library_reader.get_cached_work,
        )

    def _installed_map(self) -> dict[str, dict[str, Any]]:
        return self._installer.get_installed()

    def _build_auth_flow(self, orchestrator: AuthOrchestrator) -> DlsiteAuthFlow:
        return DlsiteAuthFlow(
            bus=self._bus,
            orchestrator=orchestrator,
            session_store=self._sessions,
            api=self._api,
            edge=lambda: self._edge,
        )

    async def is_available(self) -> bool:
        """True when a persisted DLsite session exists."""
        return self._sessions.has_session()

    async def _notify_session_expired(self) -> None:
        """Emit a one-shot warning toast when DLsite session cookies expire."""
        if self._session_expired_notified:
            return
        self._session_expired_notified = True
        await self._bus.emit(
            Events.LAUNCHER_STAGE,
            severity="warning",
            i18n_title_key="toasts.header.dlsite",
            i18n_key="toasts.dlsite.sessionExpired",
            duration_ms=12000,
            store=STORE_NAME,
        )

    async def start_auth(self, **kwargs: Any) -> AuthResult:
        """Open the shared Edge window to sign in to DLsite."""
        del kwargs
        self._session_expired_notified = False
        return await self._start_browser_sign_in()

    async def complete_auth(self, **kwargs: Any) -> AuthResult:
        """DLsite completes asynchronously through the browser monitor."""
        del kwargs
        if self._sessions.has_session():
            return AuthResult(
                success=True,
                action="authenticated",
                tokens_cached=True,
                store=STORE_NAME,
            )
        return AuthResult(
            success=False,
            error="Not authenticated — sign in via browser first",
            store=STORE_NAME,
        )

    async def logout(self) -> Result:
        if self._auth is not None:
            return await self._auth.logout()
        self._sessions.clear()
        return Result(success=True, store=STORE_NAME)

    async def get_library(self, *, force: bool = False) -> list[Game] | None:
        try:
            games = await self._library_reader.get_library(force=force)
            self._session_expired_notified = False
            return games
        except DlsiteAuthError:
            logger.warning("[DlsiteStore] session expired during get_library")
            await self._notify_session_expired()
            return None
        except Exception:
            logger.exception("[DlsiteStore] get_library failed")
            return None

    async def install_game(
        self,
        game_id: str,
        base_path: str | None = None,
        progress_cb: ProgressCallback | None = None,
        **kwargs: Any,
    ) -> InstallResult:
        result = await self._installer.install_game(
            game_id,
            install_path=base_path or kwargs.get("install_path"),
            local_archive=kwargs.get("local_archive"),
            progress_callback=progress_cb or kwargs.get("progress_callback"),
        )
        if result.success and result.metadata.get("serial_count"):
            await self._bus.emit(
                Events.LAUNCHER_STAGE,
                severity="info",
                i18n_title_key="toasts.header.dlsite",
                i18n_key="toasts.dlsite.serialSaved",
                game_title=str(result.metadata.get("title") or game_id),
                duration_ms=8000,
                store=STORE_NAME,
            )
        elif not result.success and result.metadata.get("auth_expired"):
            await self._notify_session_expired()
        return result

    async def cleanup_partial_download(self, game_id: str) -> None:
        await self._installer.cleanup_partial_download(game_id)

    async def check_for_updates(self) -> list[str]:
        """Return installed DLsite ``workno`` IDs whose remote revision changed."""
        if not self._sessions.has_session():
            return []
        installed = self._installed_map()
        tracked: dict[str, str] = {
            gid: str(rec.get("installed_revision") or "")
            for gid, rec in installed.items()
            if isinstance(rec, dict) and str(rec.get("installed_revision") or "")
        }
        if not tracked:
            return []
        try:
            works = await self._api.get_works(list(tracked.keys()))
        except DlsiteAuthError:
            await self._notify_session_expired()
            return []
        except Exception:
            logger.debug("[DlsiteStore] check_for_updates failed", exc_info=True)
            return []
        updatable: list[str] = []
        for work in works:
            workno = str(work.get("workno") or "").strip()
            baseline = tracked.get(workno)
            if not baseline:
                continue
            remote_rev = dlsite_work_revision(work)
            if remote_rev and remote_rev != baseline:
                updatable.append(workno)
        return updatable

    async def shutdown(self) -> None:
        if self._auth is not None:
            self._auth._stop_steering()
