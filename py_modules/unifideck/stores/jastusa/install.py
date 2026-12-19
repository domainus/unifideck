"""JAST USA install pipeline — fetch links, generate CDN URL, download, unpack."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from unifideck.core.types import InstallResult, Result
from unifideck.stores.shared.archive_extract import (
    discard_partial_extract,
    free_game_dir,
    mkdir_p,
    prepare_install_root,
    sanitize_dir_name,
    unpack_or_stage,
    zip_install_size,
)
from unifideck.stores.shared.http_download import (
    ProgressCallback,
    parse_content_disposition_filename,
    safe_download_filename,
    stream_response_to_file,
)
from unifideck.stores.shared.install_markers import (
    InstallMarkerStore,
    uninstall_marked_game,
)
from unifideck.stores.shared.install_target import announce_install_target
from unifideck.stores.shared.launch_target import find_executable

from .api import (
    JastDownloadLink,
    JastUsaApiClient,
    JastUsaAuthError,
    parse_game_links,
    select_game_links,
)
from .auth import JastUsaAuth

logger = logging.getLogger(__name__)

STORE_NAME = "jastusa"
_LOG_PREFIX = "[JastUsaInstaller]"


class JastUsaInstaller:
    """Downloads, extracts, and registers JAST USA games."""

    def __init__(
        self,
        *,
        api: JastUsaApiClient,
        auth: JastUsaAuth,
        default_install_root: str,
        download_dir: str,
        game_lookup: Any,
        library_refresher: Any,
    ) -> None:
        self._api = api
        self._auth = auth
        self._default_install_root = Path(default_install_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._game_lookup = game_lookup
        self._library_refresher = library_refresher
        self._markers = InstallMarkerStore("jastusa_installed", log_tag="JastUsaInstaller")

    def get_install_info(self, game_id: str) -> dict[str, Any] | None:
        return self._markers.load(game_id)

    def get_installed(self) -> dict[str, dict[str, Any]]:
        return self._markers.load_all()

    async def _resolve_meta(self, game_id: str) -> dict[str, Any] | None:
        cached: dict[str, Any] | None = (
            self._game_lookup(game_id) if self._game_lookup else None
        )
        if cached and cached.get("translation_id"):
            return cached
        if self._library_refresher is not None:
            with contextlib.suppress(Exception):
                await self._library_refresher()
            refreshed: dict[str, Any] | None = (
                self._game_lookup(game_id) if self._game_lookup else None
            )
            return refreshed
        return cached

    async def _fetch_selected_links(
        self, game_id: str,
    ) -> tuple[str, list[JastDownloadLink], bool, str]:
        meta = await self._resolve_meta(game_id)
        if not meta or not meta.get("translation_id"):
            raise RuntimeError(
                f"No JAST USA download metadata found for game {game_id}; sync library first",
            )
        title = str(meta.get("title") or f"JAST Game {game_id}")
        translation_id = int(meta["translation_id"])

        token = await self._auth.get_access_token()
        if not token:
            raise JastUsaAuthError("Not authenticated with JAST USA")
        try:
            payload = await self._api.get_game_translations(token, translation_id)
        except JastUsaAuthError:
            token = await self._auth.get_access_token(force_refresh=True)
            if not token:
                raise
            payload = await self._api.get_game_translations(token, translation_id)

        links = parse_game_links(payload.get("gamePathLinks"))
        chosen, prefer_native = select_game_links(links)
        if not chosen:
            raise RuntimeError(f"No Linux or Windows download links available for {title}")
        return title, chosen, prefer_native, token

    async def get_game_size(self, game_id: str) -> int | None:
        """Probe Content-Length for the game's primary download link(s)."""
        try:
            _, chosen, _, token = await self._fetch_selected_links(game_id)
            total = 0
            for link in chosen:
                url = await self._api.generate_download_link(
                    token, link.game_id, link.game_link_id,
                )
                size = await self._api.head_content_length(url)
                if size:
                    total += size
            return total or None
        except Exception as exc:
            logger.debug("%s get_game_size(%s) failed: %s", _LOG_PREFIX, game_id, exc)
            return None

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        """Download and unpack *game_id* into *install_path*."""
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_install_root,
        )

        staging = self._download_dir / sanitize_dir_name(game_id, fallback="jast")
        created_dir: Path | None = None
        try:
            title, chosen, prefer_native, token = await self._fetch_selected_links(game_id)
            downloaded_files = await self._download_links(
                token,
                chosen,
                staging=staging,
                game_id=game_id,
                progress_callback=progress_callback,
            )
            if progress_callback:
                await progress_callback({"phase": "extracting"})

            dir_name = sanitize_dir_name(title, fallback=f"jast_{game_id}")
            game_dir = await asyncio.to_thread(
                free_game_dir,
                target_root,
                dir_name,
                store_name=STORE_NAME,
                display_label="JAST USA",
                game_id=game_id,
            )
            if not await asyncio.to_thread(game_dir.exists):
                created_dir = game_dir

            primary = downloaded_files[0]
            await announce_install_target(
                progress_callback,
                game_dir,
                await asyncio.to_thread(zip_install_size, primary),
            )
            await unpack_or_stage(downloaded_files, game_dir)

            exe_path = await asyncio.to_thread(
                find_executable,
                str(game_dir),
                prefer_native=prefer_native,
                title=title,
            )
            self._markers.save(
                game_id,
                {
                    "title": title,
                    "install_path": str(game_dir),
                    "exe_path": exe_path or "",
                    "prefer_native": prefer_native,
                },
            )
            return InstallResult(
                success=True,
                store=STORE_NAME,
                game_id=game_id,
                install_path=str(game_dir),
                metadata={
                    "exe_path": exe_path or "",
                    "title": title,
                },
            )
        except asyncio.CancelledError:
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            raise
        except Exception as exc:
            logger.exception("%s install_game(%s) failed", _LOG_PREFIX, game_id)
            return InstallResult(
                success=False,
                error=str(exc),
                store=STORE_NAME,
                game_id=game_id,
            )
        finally:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging, ignore_errors=True)

    async def uninstall_game(self, game_id: str) -> Result:
        """Delete the installed game directory and its marker."""
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)

    async def _download_links(
        self,
        token: str,
        links: list[JastDownloadLink],
        *,
        staging: Path,
        game_id: str,
        progress_callback: ProgressCallback | None,
    ) -> list[Path]:
        await asyncio.to_thread(mkdir_p, staging)
        files: list[Path] = []
        downloaded_so_far = 0
        started = time.monotonic()

        async with self._api.create_download_session() as session:
            for index, link in enumerate(links, start=1):
                url = await self._api.generate_download_link(
                    token, link.game_id, link.game_link_id,
                )
                async with session.get(url, allow_redirects=True) as resp:
                    if resp.status != 200:
                        raise RuntimeError(
                            f"JAST USA download {link.label} returned HTTP {resp.status}",
                        )
                    cd_name = parse_content_disposition_filename(
                        resp.headers.get("Content-Disposition", ""),
                    )
                    default_name = f"jast_{game_id}_{index}.zip"
                    filename = safe_download_filename(
                        cd_name, fallback_url=str(resp.url), default_name=default_name,
                    )
                    dest = staging / filename
                    written = await stream_response_to_file(
                        resp,
                        dest,
                        progress_callback=progress_callback,
                        base_downloaded=downloaded_so_far,
                        start_time=started,
                        log_prefix=_LOG_PREFIX,
                    )
                    downloaded_so_far += written
                    files.append(dest)
        return files
