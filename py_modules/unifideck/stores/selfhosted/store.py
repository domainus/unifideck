"""Self-Hosted Store — Layer-4 ``StoreBase`` implementation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from unifideck.core.types import (
    AuthResult,
    Game,
    InstallResult,
    Result,
    StoreInfo,
)
from unifideck.stores.shared.http_download import ProgressCallback
from unifideck.stores.shared.install_markers import ArchiveStoreMixin
from unifideck.stores.shared.store_base import StoreBase

from .api import SelfHostedApiClient
from .auth import DEFAULT_CONFIG_FILE, SelfHostedAuth
from .install import SelfHostedInstaller
from .library import SelfHostedLibraryReader

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)

STORE_NAME = "selfhosted"
_DEFAULT_INSTALL_ROOT = "~/Games/Self-Hosted"
_DEFAULT_DOWNLOAD_DIR = "~/.local/share/unifideck/selfhosted_downloads"


class SelfHostedStore(ArchiveStoreMixin, StoreBase):
    """Connector for a user-hosted Unifideck store server (e.g. on TrueNAS)."""

    store_info = StoreInfo(
        name="selfhosted",
        display_name="Self-Hosted",
        auth_method="manual",
        icon_asset="selfhosted.png",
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
        cfg = (config.get("stores.selfhosted") if config else None) or {}

        self._api = SelfHostedApiClient()
        self._auth = SelfHostedAuth(
            self._api,
            config_file=cfg.get("config_file", DEFAULT_CONFIG_FILE),
        )
        self._library_reader = SelfHostedLibraryReader(
            api=self._api,
            auth=self._auth,
            installed_loader=self._installed_map,
        )
        self._installer: SelfHostedInstaller = SelfHostedInstaller(
            api=self._api,
            auth=self._auth,
            default_install_root=cfg.get("default_install_root", _DEFAULT_INSTALL_ROOT),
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
            api_token=str(kwargs.get("api_token") or ""),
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
            )
        return AuthResult(
            success=False,
            error="Not connected — configure server URL first",
            store=STORE_NAME,
        )

    async def logout(self) -> Result:
        return await self._auth.logout()

    async def get_library(self, *, force: bool = False) -> list[Game] | None:
        try:
            return await self._library_reader.get_library(force=force)
        except Exception:
            logger.exception("[SelfHostedStore] get_library failed")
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

    async def check_for_updates(self) -> list[str]:
        if not self._auth.is_authenticated():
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
            payload = await self._api.get_catalog(
                self._auth.server_url,
                api_token=self._auth.api_token,
                verify_ssl=self._auth.verify_ssl,
            )
        except Exception:
            logger.debug("[SelfHostedStore] update check failed", exc_info=True)
            return []
        remote_revs = {
            str(item.get("id") or ""): str(item.get("revision") or "")
            for item in payload.get("games", [])
            if isinstance(item, dict)
        }
        return [
            gid
            for gid, baseline in tracked.items()
            if remote_revs.get(gid) and remote_revs[gid] != baseline
        ]
