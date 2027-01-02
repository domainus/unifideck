"""FANZA / DMM install pipeline — Doujin/DLsoft archives + DMM Game Player CDN."""

from __future__ import annotations

import asyncio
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
    resumable_download_part,
)
from unifideck.stores.shared.install_markers import (
    InstallMarkerStore,
    uninstall_marked_game,
)
from unifideck.stores.shared.playdrm import remove_playdrm_for_launch
from unifideck.stores.shared.softdenchi import remove_softdenchi_for_launch
from unifideck.stores.shared.zip_install import (
    prepare_archive,
    staged_install,
    unpack_install,
)

from .dgp_api import DgpAuthError, DmmDgpApiClient
from .dgp_install import install_dgp_game, safe_dgp_file_path
from .session import parse_dmm_game_id
from .web_api import (
    DmmWebApiClient,
    DmmWebAuthError,
    DmmWebDownloadPlan,
    parse_size_text,
    volume_mb_to_bytes,
)

logger = logging.getLogger(__name__)

STORE_NAME = "dmm"
_LOG_PREFIX = "[DmmInstaller]"


class DmmInstaller:
    """Downloads, unpacks, and tracks installed FANZA / DMM games."""

    def __init__(
        self,
        *,
        web_api: DmmWebApiClient,
        dgp_api: DmmDgpApiClient,
        default_install_root: str,
        download_dir: str,
        game_lookup: Any,
        size_saver: Any = None,
    ) -> None:
        self._web_api = web_api
        self._dgp_api = dgp_api
        self._default_install_root = Path(default_install_root).expanduser()
        self._download_dir = Path(download_dir).expanduser()
        self._game_lookup = game_lookup
        self._size_saver = size_saver
        self._markers = InstallMarkerStore("dmm_installed", log_tag="DmmInstaller")

    def get_install_info(self, game_id: str) -> dict[str, Any] | None:
        return self._markers.load(game_id)

    def get_installed(self) -> dict[str, dict[str, Any]]:
        return self._markers.load_all()

    async def get_game_size(self, game_id: str) -> int | None:
        cached = self._game_lookup(game_id) if self._game_lookup else None
        size = (cached or {}).get("size_bytes")
        if isinstance(size, int) and size > 0:
            return size

        floor, raw_id, game_type = parse_dmm_game_id(game_id)
        probed = await self._probe_remote_size(floor, raw_id, game_type, cached or {})
        if probed and probed > 0 and self._size_saver:
            self._size_saver(game_id, probed)
        return probed

    async def _probe_remote_size(
        self, floor: str, raw_id: str, game_type: str, cached: dict[str, Any],
    ) -> int | None:
        try:
            if floor == "doujin":
                detail = await self._web_api.get_doujin_detail(raw_id)
                return parse_size_text(detail.get("fileSize"))
            if floor == "dlsoft":
                parent = str(cached.get("parent_product_id") or "") or None
                detail = await self._web_api.get_dlsoft_detail(
                    raw_id, parent_product_id=parent,
                )
                raw_dl = detail.get("download")
                dl: dict[str, Any] = raw_dl if isinstance(raw_dl, dict) else {}
                return volume_mb_to_bytes(dl.get("volume"))
            if floor == "dgp":
                return await self._dgp_api.get_store_button_size(raw_id, game_type)
        except Exception as exc:
            logger.debug("%s size probe failed for %s: %s", _LOG_PREFIX, raw_id, exc)
        return None

    def _cached_game_info(self, game_id: str) -> tuple[str, int, Path, dict[str, Any]]:
        cached = (self._game_lookup(game_id) if self._game_lookup else None) or {}
        title = str(cached.get("title") or game_id)
        expected_total = int(cached.get("size_bytes") or 0)
        staging = self._download_dir / sanitize_dir_name(game_id, fallback="game")
        return title, expected_total, staging, cached

    async def install_game(
        self,
        game_id: str,
        *,
        install_path: str | None = None,
        local_archive: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> InstallResult:
        """Install *game_id* via archive download/import or DGP v5 CDN."""
        target_root = await asyncio.to_thread(
            prepare_install_root, install_path, self._default_install_root,
        )
        floor, raw_id, game_type = parse_dmm_game_id(game_id)
        if floor == "dgp" and not local_archive:
            return await self._install_dgp(
                game_id,
                product_id=raw_id,
                game_type=game_type,
                target_root=target_root,
                progress_callback=progress_callback,
            )
        return await self._install_web_archive(
            game_id,
            floor=floor,
            raw_id=raw_id,
            target_root=target_root,
            local_archive=local_archive,
            progress_callback=progress_callback,
        )

    async def _install_dgp(
        self,
        game_id: str,
        *,
        product_id: str,
        game_type: str,
        target_root: Path,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        title, _, _, _ = self._cached_game_info(game_id)
        existing = self._markers.load(game_id) or {}
        existing_dir = str(existing.get("install_path") or "") or None
        created_dir: Path | None = None
        try:
            outcome = await install_dgp_game(
                self._dgp_api,
                game_id=game_id,
                product_id=product_id,
                game_type=game_type,
                title=title,
                target_root=target_root,
                existing_dir=existing_dir,
                progress_callback=progress_callback,
            )
            created_dir = outcome.created_dir
            exe_path = await self._resolve_dgp_exe(
                outcome.game_dir, outcome.exec_file_name, title,
            )
            removal = await asyncio.to_thread(
                remove_softdenchi_for_launch, outcome.game_dir, exe_path,
            )
            exe_path = removal.exe_path
            playdrm = await asyncio.to_thread(
                remove_playdrm_for_launch, outcome.game_dir, exe_path,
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
                    "floor": "dgp",
                    "product_id": product_id,
                    "game_type": game_type,
                    "install_path": str(outcome.game_dir),
                    "exe_path": exe_path,
                    "installed_revision": outcome.latest_version,
                    **softdenchi_fields,
                },
            )
            return InstallResult(
                success=True,
                store=STORE_NAME,
                game_id=game_id,
                install_path=str(outcome.game_dir),
                metadata={
                    "exe_path": exe_path,
                    "title": title,
                    "floor": "dgp",
                    "version": outcome.latest_version,
                    **softdenchi_fields,
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await discard_partial_extract(
                created_dir, store_name=STORE_NAME, game_id=game_id,
            )
            logger.exception("%s DGP install(%s) failed", _LOG_PREFIX, game_id)
            return InstallResult(
                success=False,
                error=str(exc),
                store=STORE_NAME,
                game_id=game_id,
                metadata={"auth_expired": isinstance(exc, DgpAuthError)},
            )

    @staticmethod
    async def _resolve_dgp_exe(
        game_dir: Path, exec_file_name: str, title: str,
    ) -> str:
        if exec_file_name:
            try:
                candidate = safe_dgp_file_path(game_dir, exec_file_name)
                if candidate.is_file():
                    return str(candidate)
            except RuntimeError:
                pass
        return await asyncio.to_thread(
            require_launch_target, game_dir, prefer_native=False, title=title,
        )

    async def _resolve_web_plan(
        self, game_id: str, floor: str, raw_id: str, cached: dict[str, Any],
    ) -> DmmWebDownloadPlan:
        if floor == "doujin":
            return await self._web_api.resolve_doujin_download(game_id, raw_id)
        if floor == "dlsoft":
            parent = str(cached.get("parent_product_id") or "") or None
            return await self._web_api.resolve_dlsoft_download(
                game_id, raw_id, parent_product_id=parent,
            )
        raise RuntimeError(f"Unsupported DMM game ID: {game_id}")

    async def _install_web_archive(
        self,
        game_id: str,
        *,
        floor: str,
        raw_id: str,
        target_root: Path,
        local_archive: str | None,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        title, expected_total, staging, cached = self._cached_game_info(game_id)
        created_dir: Path | None = None
        try:
            async with staged_install(staging, local_archive) as local:
                if local:
                    downloaded_files = local
                    plan = DmmWebDownloadPlan(game_id=game_id, urls=())
                else:
                    plan = await self._resolve_web_plan(game_id, floor, raw_id, cached)
                    downloaded_files = await self._download_plan_files(
                        plan,
                        staging=staging,
                        expected_total=plan.size_bytes or expected_total,
                        progress_callback=progress_callback,
                    )
                game_dir, created_dir = await prepare_archive(
                    downloaded_files,
                    target_root,
                    title,
                    game_id,
                    store=STORE_NAME,
                    label="FANZA / DMM",
                    local=bool(local),
                    progress=progress_callback,
                )
                return await self._extract_and_register(
                    game_id=game_id,
                    floor=floor,
                    title=title,
                    plan=plan,
                    downloaded_files=downloaded_files,
                    staging=staging,
                    game_dir=game_dir,
                    revision=str(cached.get("revision") or ""),
                    progress_callback=progress_callback,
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
                store=STORE_NAME,
                game_id=game_id,
                metadata={
                    "auth_expired": isinstance(exc, (DmmWebAuthError, DownloadLoginError)),
                },
            )

    async def _extract_and_register(
        self,
        *,
        game_id: str,
        floor: str,
        title: str,
        plan: DmmWebDownloadPlan,
        downloaded_files: list[Path],
        staging: Path,
        game_dir: Path,
        revision: str,
        progress_callback: ProgressCallback | None,
    ) -> InstallResult:
        await unpack_install(downloaded_files, game_dir, staging, progress_callback)
        exe_path = await asyncio.to_thread(
            require_launch_target, game_dir, prefer_native=False, title=title,
        )
        removal = await asyncio.to_thread(
            remove_softdenchi_for_launch, game_dir, exe_path,
        )
        exe_path = removal.exe_path
        playdrm = await asyncio.to_thread(
            remove_playdrm_for_launch, game_dir, exe_path,
        )
        exe_path = playdrm.exe_path
        installed_rev = revision if plan.urls else ""
        softdenchi_fields = {
            **removal.marker_fields(),
            **playdrm.marker_fields(),
        }
        self._markers.save(
            game_id,
            {
                "title": title,
                "floor": floor,
                "install_path": str(game_dir),
                "exe_path": exe_path,
                "installed_revision": installed_rev,
                "has_softdenchi": plan.has_softdenchi,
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
                "floor": floor,
                "has_softdenchi": plan.has_softdenchi,
                **softdenchi_fields,
            },
        )

    async def _download_plan_files(
        self,
        plan: DmmWebDownloadPlan,
        *,
        staging: Path,
        expected_total: int,
        progress_callback: ProgressCallback | None,
    ) -> list[Path]:
        await asyncio.to_thread(mkdir_p, staging)
        files: list[Path] = []
        downloaded_so_far = 0
        started = time.monotonic()

        async with self._web_api.create_download_session() as session:
            for index, url in enumerate(plan.urls, start=1):
                default_name = (
                    f"{plan.game_id}.part{index}.bin"
                    if len(plan.urls) > 1
                    else f"{plan.game_id}.zip"
                )
                dest, part_size = await resumable_download_part(
                    session,
                    url,
                    staging=staging,
                    part_key=f"part{index}",
                    default_name=default_name,
                    error_label=f"DMM download part {index}",
                    progress_callback=progress_callback,
                    base_downloaded=downloaded_so_far,
                    total_override=expected_total if len(plan.urls) > 1 else 0,
                    start_time=started,
                    log_prefix=_LOG_PREFIX,
                )
                downloaded_so_far += part_size
                files.append(dest)
        return files

    async def cleanup_partial_download(self, game_id: str) -> None:
        _, _, staging, _ = self._cached_game_info(game_id)
        await asyncio.to_thread(shutil.rmtree, staging, True)

    async def uninstall_game(self, game_id: str) -> Result:
        return await uninstall_marked_game(self._markers, STORE_NAME, game_id)
