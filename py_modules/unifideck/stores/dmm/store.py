"""FANZA / DMM store — Layer-4 ``StoreBase`` implementation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unifideck.auth.orchestrator import AuthOrchestrator
from unifideck.core.types import (
    Game,
    InstallResult,
    StoreInfo,
)
from unifideck.stores.shared.browser_auth_rebuild import BrowserSessionStoreMixin
from unifideck.stores.shared.http_download import ProgressCallback
from unifideck.stores.shared.install_markers import ArchiveStoreMixin
from unifideck.stores.shared.store_base import StoreBase

from .auth import DmmAuthFlow
from .dgp_api import DgpAuthError, DmmDgpApiClient
from .install import DmmInstaller
from .library import DmmLibraryReader
from .session import DEFAULT_SESSION_FILE, DmmSessionStore, parse_dmm_game_id
from .web_api import DmmWebApiClient, DmmWebAuthError

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)

STORE_NAME = "dmm"
_DEFAULT_INSTALL_ROOT = "~/Games/FANZA_DMM"
_DEFAULT_DOWNLOAD_DIR = "~/.local/share/unifideck/dmm_downloads"


class DmmStore(BrowserSessionStoreMixin, ArchiveStoreMixin, StoreBase):
    """FANZA / DMM connector — Doujin & DLsoft downloads + DMM Game Player v5."""

    store_info = StoreInfo(
        name="dmm",
        display_name="FANZA / DMM",
        auth_method="oauth_cli",
        icon_asset="dmm.png",
        supports_install=True,
    )

    def __init__(
        self,
        bus: EventBus,
        cache: CacheManager,
        plugin_dir: str | None = None,
        config: ConfigManager | None = None,
    ) -> None:
        """Initialise the FANZA / DMM store connector."""
        super().__init__(bus, cache, plugin_dir, config)
        cfg = (config.get("stores.dmm") if config else None) or {}
        self._browser_monitor: Any = None
        self._edge: Any = None
        self._auth: DmmAuthFlow | None = None
        self._session_expired_notified = False

        self._sessions = DmmSessionStore(
            session_file=cfg.get("session_file", DEFAULT_SESSION_FILE),
        )
        self._web_api = DmmWebApiClient(self._sessions)
        self._dgp_api = DmmDgpApiClient(self._sessions)
        self._library_reader = DmmLibraryReader(
            sessions=self._sessions,
            web_api=self._web_api,
            dgp_api=self._dgp_api,
            installed_loader=self._installed_map,
        )
        self._installer: DmmInstaller = DmmInstaller(
            web_api=self._web_api,
            dgp_api=self._dgp_api,
            default_install_root=cfg.get("default_install_root", _DEFAULT_INSTALL_ROOT),
            download_dir=cfg.get("download_dir", _DEFAULT_DOWNLOAD_DIR),
            game_lookup=self._library_reader.get_cached_game,
            size_saver=self._library_reader.save_game_size,
        )

    def _installed_map(self) -> dict[str, dict[str, Any]]:
        return self._installer.get_installed()

    def _build_auth_flow(self, orchestrator: AuthOrchestrator) -> DmmAuthFlow:
        return DmmAuthFlow(
            bus=self._bus,
            orchestrator=orchestrator,
            session_store=self._sessions,
            web_api=self._web_api,
            dgp_api=self._dgp_api,
            edge=lambda: self._edge,
        )

    async def get_library(self, *, force: bool = False) -> list[Game] | None:
        try:
            games = await self._library_reader.get_library(force=force)
            self._session_expired_notified = False
            return games
        except (DmmWebAuthError, DgpAuthError):
            logger.warning("[DmmStore] session expired during get_library")
            await self._notify_session_expired()
            return None
        except Exception:
            logger.exception("[DmmStore] get_library failed")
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
        if not result.success and result.metadata.get("auth_expired"):
            await self._notify_session_expired()
        return result

    async def cleanup_partial_download(self, game_id: str) -> None:
        await self._installer.cleanup_partial_download(game_id)

    async def _is_dgp_update_available(
        self, gid: str, rec: dict[str, Any],
    ) -> bool | None:
        """Return True if *gid* has a newer DGP version, None on auth error."""
        floor, product_id, game_type = parse_dmm_game_id(gid)
        baseline = str(rec.get("installed_revision") or "")
        if floor != "dgp" or not baseline:
            return False
        try:
            info = await self._dgp_api.get_launch_info(product_id, game_type)
            latest = str(info.get("latest_version") or "")
            return bool(latest and latest != baseline)
        except DgpAuthError:
            await self._notify_session_expired()
            return None
        except Exception:
            logger.debug("[DmmStore] update check failed for %s", gid, exc_info=True)
            return False

    async def check_for_updates(self) -> list[str]:
        """Return installed DMM Game Player IDs whose ``latest_version`` changed."""
        if not self._sessions.has_dgp_session():
            return []
        updatable: list[str] = []
        for gid, rec in self._installed_map().items():
            status = await self._is_dgp_update_available(gid, rec)
            if status is None:
                break
            if status:
                updatable.append(gid)
        return updatable
