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
    mkdir_p,
    prepare_install_root,
    sanitize_dir_name,
)
from unifideck.stores.shared.archive_validation import (
    DownloadLoginError,
    require_launch_target,
)
from unifideck.stores.shared.http_download import (
    ProgressCallback,
    find_completed_staged_part,
    resumable_download_part,
)
from unifideck.stores.shared.install_markers import (
    InstallMarkerStore,
    uninstall_marked_game,
)
from unifideck.stores.shared.playdrm import remove_playdrm_for_launch
from unifideck.stores.shared.softdenchi import remove_softdenchi_for_launch
from unifideck.stores.shared.zip_install import prepare_archive, staged_install, unpack_install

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


def jast_links_revision(links: list[JastDownloadLink]) -> str:
    """Build a deterministic revision fingerprint for selected JAST links."""
    parts = sorted(
        f"{lnk.game_link_id}:{lnk.version.strip()}:{lnk.label.strip()}"
        for lnk in links
    )
    return "|".join(parts)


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
        size_saver: Any = None,
    ) -> None:
        self._api = api
        self._auth = auth
        self._default_install_root = Path(default_install_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._game_lookup = game_lookup
        self._library_refresher = library_refresher
        self._size_saver = size_saver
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

    async def _generate_link_with_refresh(
        self,
        token: str,
        link: JastDownloadLink,
        *,
        mark_downloaded: bool = True,
    ) -> tuple[str, str]:
        """Generate a signed CDN URL, refreshing an expired JWT once if needed."""
        try:
            url = await self._api.generate_download_link(
                token,
                link.game_id,
                link.game_link_id,
                mark_downloaded=mark_downloaded,
            )
            return url, token
        except JastUsaAuthError:
            refreshed = await self._auth.get_access_token(force_refresh=True)
            if not refreshed:
                raise
            url = await self._api.generate_download_link(
                refreshed,
                link.game_id,
                link.game_link_id,
                mark_downloaded=mark_downloaded,
            )
            return url, refreshed

    async def _probe_links_size(
        self,
        token: str,
        links: list[JastDownloadLink],
    ) -> tuple[int, str]:
        """Sum ``HEAD Content-Length`` across *links* without marking downloaded."""
        total = 0
        current_token = token
        for link in links:
            url, current_token = await self._generate_link_with_refresh(
                current_token, link, mark_downloaded=False,
            )
            size = await self._api.head_content_length(url)
            if size:
                total += size
        return total, current_token

    async def get_game_size(self, game_id: str) -> int | None:
        """Probe Content-Length for the game's primary download link(s), cached."""
        cached = self._game_lookup(game_id) if self._game_lookup else None
        cached_size = (cached or {}).get("size_bytes")
        if isinstance(cached_size, int) and cached_size > 0:
            return cached_size
        try:
            _, chosen, _, token = await self._fetch_selected_links(game_id)
            total, _ = await self._probe_links_size(token, chosen)
            if total > 0 and self._size_saver is not None:
                self._size_saver(game_id, total)
            return total or None
        except Exception as exc:
            logger.debug("%s get_game_size(%s) failed: %s", _LOG_PREFIX, game_id, exc)
            return None

    async def _extract_and_register(
        self,
        *,
        game_id: str,
        title: str,
        prefer_native: bool,
        downloaded_files: list[Path],
        staging: Path,
        game_dir: Path,
        progress_callback: ProgressCallback | None,
        links: list[JastDownloadLink] | None = None,
    ) -> InstallResult:
        await unpack_install(downloaded_files, game_dir, staging, progress_callback)
        exe_path = await asyncio.to_thread(
            require_launch_target,
            game_dir,
            prefer_native=prefer_native,
            title=title,
        )
        removal = await asyncio.to_thread(
            remove_softdenchi_for_launch, game_dir, exe_path,
        )
        exe_path = removal.exe_path
        playdrm = await asyncio.to_thread(
            remove_playdrm_for_launch, game_dir, exe_path,
        )
        exe_path = playdrm.exe_path
        softdenchi_fields = {
            **removal.marker_fields(),
            **playdrm.marker_fields(),
        }
        self._markers.save(
            game_id,
            {
                "title": title,
                "install_path": str(game_dir),
                "exe_path": exe_path,
                "prefer_native": prefer_native,
                "installed_revision": jast_links_revision(links or []),
                **softdenchi_fields,
            },
        )
        return InstallResult(
            success=True,
            store=STORE_NAME,
            game_id=game_id,
            install_path=str(game_dir),
            metadata={
                "exe_path": exe_path,
                "title": title,
                **softdenchi_fields,
            },
        )

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        local_archive: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        """Download and unpack *game_id* into *install_path*."""
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_install_root,
        )
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="jast")
        created_dir: Path | None = None
        try:
            async with staged_install(staging, local_archive) as local:
                if local:
                    downloaded_files = local
                    cached = self._game_lookup(game_id) if self._game_lookup else None
                    title = str((cached or {}).get("title") or game_id)
                    chosen: list[JastDownloadLink] = []
                    prefer_native = True
                else:
                    title, chosen, prefer_native, token = await self._fetch_selected_links(game_id)
                    downloaded_files = await self._download_links(
                        token,
                        chosen,
                        staging=staging,
                        game_id=game_id,
                        progress_callback=progress_callback,
                    )
                game_dir, created_dir = await prepare_archive(
                    downloaded_files, target_root, title, game_id, store=STORE_NAME,
                    label="JAST USA", local=bool(local), progress=progress_callback,
                )
                return await self._extract_and_register(
                    staging=staging,
                    game_id=game_id,
                    title=title,
                    prefer_native=prefer_native,
                    downloaded_files=downloaded_files,
                    game_dir=game_dir,
                    progress_callback=progress_callback,
                    links=chosen,
                )
        except asyncio.CancelledError:
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            raise
        except Exception as exc:
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            logger.exception("%s install_game(%s) failed", _LOG_PREFIX, game_id)
            return InstallResult(
                success=False,
                error=str(exc),
                metadata={"auth_expired": isinstance(exc, (JastUsaAuthError, DownloadLoginError))},
                store=STORE_NAME,
                game_id=game_id,
            )

    async def cleanup_partial_download(self, game_id: str) -> None:
        """Delete preserved staging files when the user explicitly cancels."""
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="jast")
        await asyncio.to_thread(shutil.rmtree, staging, True)

    async def uninstall_game(self, game_id: str) -> Result:
        """Delete the installed game directory and its marker."""
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)

    async def _expected_multi_part_total(
        self,
        token: str,
        links: list[JastDownloadLink],
        game_id: str,
    ) -> tuple[int, str]:
        """Resolve aggregate byte size for multi-link downloads."""
        if len(links) <= 1:
            return 0, token
        cached = self._game_lookup(game_id) if self._game_lookup else None
        cached_size = (cached or {}).get("size_bytes")
        if isinstance(cached_size, int) and cached_size > 0:
            return cached_size, token
        try:
            total, current_token = await self._probe_links_size(token, links)
            if total > 0 and self._size_saver is not None:
                self._size_saver(game_id, total)
            return total, current_token
        except Exception as exc:
            logger.debug("%s multi-part size probe skipped: %s", _LOG_PREFIX, exc)
            return 0, token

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
        expected_total, current_token = await self._expected_multi_part_total(
            token, links, game_id,
        )
        files: list[Path] = []
        downloaded_so_far = 0
        started = time.monotonic()

        async with self._api.create_download_session() as session:
            for index, link in enumerate(links, start=1):
                part_key = f"link_{link.game_link_id}"
                completed = await asyncio.to_thread(
                    find_completed_staged_part, staging, part_key,
                )
                if completed is not None:
                    dest, part_size = completed
                    downloaded_so_far += part_size
                    files.append(dest)
                    continue
                url, current_token = await self._generate_link_with_refresh(
                    current_token, link, mark_downloaded=True,
                )
                dest, part_size = await resumable_download_part(
                    session,
                    url,
                    staging=staging,
                    part_key=part_key,
                    default_name=f"jast_{game_id}_{index}.zip",
                    error_label=f"JAST USA download {link.label}",
                    progress_callback=progress_callback,
                    base_downloaded=downloaded_so_far,
                    total_override=expected_total,
                    start_time=started,
                    log_prefix=_LOG_PREFIX,
                )
                downloaded_so_far += part_size
                files.append(dest)
        return files
