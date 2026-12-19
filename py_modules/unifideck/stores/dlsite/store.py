"""DLsite store — Layer-4 ``StoreBase`` implementation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.core.types import (
    AuthResult,
    Game,
    InstallResult,
    Result,
    StoreInfo,
)
from unifideck.stores.shared.browser_auth_rebuild import BrowserAuthRebuildMixin
from unifideck.stores.shared.http_download import ProgressCallback
from unifideck.stores.shared.install_markers import ArchiveStoreMixin
from unifideck.stores.shared.store_base import StoreBase

from .api import DEFAULT_SESSION_FILE, DlsiteApiClient, DlsiteSessionStore
from .auth import DlsiteAuthFlow
from .install import DlsiteInstaller
from .library import DlsiteLibraryReader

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

    async def start_auth(self, **kwargs: Any) -> AuthResult:
        """Open the shared Edge window to sign in to DLsite."""
        del kwargs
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
            return await self._library_reader.get_library(force=force)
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
        return await self._installer.install_game(
            game_id,
            install_path=base_path or kwargs.get("install_path"),
            progress_callback=progress_cb or kwargs.get("progress_callback"),
        )

    async def shutdown(self) -> None:
        if self._auth is not None:
            self._auth._stop_steering()
