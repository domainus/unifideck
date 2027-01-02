"""RomM Store — Layer-4 ``StoreBase`` implementation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unifideck.core.types import AuthResult, Game, InstallResult, Result, StoreInfo
from unifideck.launcher.emulation.emudeck import EmuDeckManager
from unifideck.stores.shared.http_download import ProgressCallback
from unifideck.stores.shared.install_markers import ArchiveStoreMixin
from unifideck.stores.shared.store_base import StoreBase

from .api import RommApiClient
from .auth import DEFAULT_CONFIG_FILE, RommAuth
from .install import RommInstaller
from .library import RommLibraryReader

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)

STORE_NAME = "romm"
_DEFAULT_PC_ROOT = "~/Games/RomM"
_DEFAULT_DOWNLOAD_DIR = "~/.local/share/unifideck/romm_downloads"


class RommStore(ArchiveStoreMixin, StoreBase):
    """Connector for a self-hosted RomM 5.x server with headless EmuDeck support."""

    store_info = StoreInfo(
        name="romm",
        display_name="RomM",
        auth_method="manual",
        icon_asset="romm.png",
        supports_install=True,
    )

    def __init__(
        self,
        bus: EventBus,
        cache: CacheManager,
        plugin_dir: str | None = None,
        config: ConfigManager | None = None,
    ) -> None:
        super().__init__(bus, cache, plugin_dir, config)
        cfg = (config.get("stores.romm") if config else None) or {}

        self._api = RommApiClient()
        self._auth = RommAuth(
            self._api,
            config_file=cfg.get("config_file", DEFAULT_CONFIG_FILE),
        )
        self._emudeck = EmuDeckManager()
        self._library_reader = RommLibraryReader(
            api=self._api,
            auth=self._auth,
            installed_loader=self._installed_map,
        )
        self._installer: RommInstaller = RommInstaller(
            api=self._api,
            auth=self._auth,
            emudeck=self._emudeck,
            default_pc_root=cfg.get("default_install_root", _DEFAULT_PC_ROOT),
            download_dir=cfg.get("download_dir", _DEFAULT_DOWNLOAD_DIR),
            game_lookup=self._library_reader.get_cached_game,
            library_refresher=self._library_reader.get_library,
        )

    def _installed_map(self) -> dict[str, dict[str, Any]]:
        return self._installer.get_installed()

    async def is_available(self) -> bool:
        return self._auth.is_authenticated()

    async def start_auth(self, **kwargs: Any) -> AuthResult:
        return await self._auth.start_auth(
            server_url=str(kwargs.get("server_url") or ""),
            auth_mode=str(kwargs.get("auth_mode") or "token"),
            api_token=str(kwargs.get("api_token") or ""),
            pairing_code=str(kwargs.get("pairing_code") or ""),
            username=str(kwargs.get("username") or ""),
            password=str(kwargs.get("password") or ""),
            verify_ssl=bool(kwargs.get("verify_ssl", True)),
        )

    async def complete_auth(self, **kwargs: Any) -> AuthResult:
        del kwargs
        if self._auth.is_authenticated():
            return AuthResult(
                success=True,
                action="authenticated",
                tokens_cached=bool(self._auth.api_token),
                store=STORE_NAME,
                metadata={
                    "server_url": self._auth.server_url,
                    "server_version": self._auth.server_version,
                },
            )
        return AuthResult(
            success=False,
            error="Not connected — configure RomM server URL first",
            store=STORE_NAME,
        )

    async def logout(self) -> Result:
        return await self._auth.logout()

    async def get_library(self, *, force: bool = False) -> list[Game] | None:
        try:
            return await self._library_reader.get_library(force=force)
        except Exception:
            logger.exception("[RommStore] get_library failed")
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
            local_archive=kwargs.get("local_archive"),
            progress_callback=progress_cb or kwargs.get("progress_callback"),
        )

    async def cleanup_partial_download(self, game_id: str) -> None:
        await self._installer.cleanup_partial_download(game_id)

    async def uninstall_game(self, game_id: str, **kwargs: Any) -> Result:
        del kwargs
        return await self._installer.uninstall_game(game_id)

    async def check_for_updates(self) -> list[str]:
        return []
