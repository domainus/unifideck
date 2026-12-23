"""JAST USA store — Layer-4 ``StoreBase`` implementation."""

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

from .api import JastUsaApiClient, parse_game_links, select_game_links
from .auth import DEFAULT_CONFIG_FILE, JastUsaAuth
from .install import JastUsaInstaller, jast_links_revision
from .library import JastUsaLibraryReader

if TYPE_CHECKING:
    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.event_bus.event_bus import EventBus

logger = logging.getLogger(__name__)

STORE_NAME = "jastusa"
_DEFAULT_INSTALL_ROOT = "~/Games/JAST USA"
_DEFAULT_DOWNLOAD_DIR = "~/.local/share/unifideck/jastusa_downloads"


class JastUsaStore(ArchiveStoreMixin, StoreBase):
    """JAST USA connector — JWT email/password auth, API v2 library & downloads."""

    store_info = StoreInfo(
        name="jastusa",
        display_name="JAST USA",
        auth_method="manual",
        icon_asset="jastusa.png",
        supports_install=True,
    )

    def __init__(
        self,
        bus: EventBus,
        cache: CacheManager,
        plugin_dir: str | None = None,
        config: ConfigManager | None = None,
    ) -> None:
        """Initialise the JAST USA store connector."""
        super().__init__(bus, cache, plugin_dir, config)
        cfg = (config.get("stores.jastusa") if config else None) or {}

        self._api = JastUsaApiClient()
        self._auth = JastUsaAuth(
            self._api,
            config_file=cfg.get("config_file", DEFAULT_CONFIG_FILE),
        )
        self._library_reader = JastUsaLibraryReader(
            api=self._api,
            auth=self._auth,
            installed_loader=self._installed_map,
        )
        self._installer: JastUsaInstaller = JastUsaInstaller(
            api=self._api,
            auth=self._auth,
            default_install_root=cfg.get("default_install_root", _DEFAULT_INSTALL_ROOT),
            download_dir=cfg.get("download_dir", _DEFAULT_DOWNLOAD_DIR),
            game_lookup=self._library_reader.get_cached_game,
            library_refresher=self._library_reader.get_library,
            size_saver=self._library_reader.save_game_size,
        )

    def _installed_map(self) -> dict[str, dict[str, Any]]:
        return self._installer.get_installed()

    async def is_available(self) -> bool:
        """True when JAST USA tokens are stored on disk."""
        return self._auth.is_authenticated()

    async def start_auth(self, **kwargs: Any) -> AuthResult:
        """Authenticate using email and password supplied by ``connect_jastusa``."""
        return await self._auth.start_auth(
            email=str(kwargs.get("email") or ""),
            password=str(kwargs.get("password") or ""),
        )

    async def complete_auth(self, **kwargs: Any) -> AuthResult:
        """JAST USA uses single-step credential sign-in; returns cached state."""
        del kwargs
        if self._auth.is_authenticated():
            return AuthResult(
                success=True,
                action="authenticated",
                tokens_cached=True,
                store=STORE_NAME,
            )
        return AuthResult(
            success=False,
            error="Not authenticated — sign in first",
            store=STORE_NAME,
        )

    async def logout(self) -> Result:
        return await self._auth.logout()

    async def get_library(self, *, force: bool = False) -> list[Game] | None:
        try:
            return await self._library_reader.get_library(force=force)
        except Exception:
            logger.exception("[JastUsaStore] get_library failed")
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
        """Return installed JAST USA game IDs whose selected download links changed."""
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
        token = await self._auth.get_access_token()
        if not token:
            return []
        updatable: list[str] = []
        for gid, baseline in tracked.items():
            cached = self._library_reader.get_cached_game(gid) or {}
            tid = cached.get("translation_id")
            if not isinstance(tid, int):
                continue
            try:
                payload = await self._api.get_game_translations(token, tid)
                links = parse_game_links(payload.get("gamePathLinks"))
                chosen, _ = select_game_links(links)
                remote_rev = jast_links_revision(chosen)
                if remote_rev and remote_rev != baseline:
                    updatable.append(gid)
            except Exception:
                logger.debug("[JastUsaStore] update check failed for %s", gid, exc_info=True)
        return updatable
