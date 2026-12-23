"""Resumable ZIP installs shared by DLsite and JAST USA."""
from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from .archive_extract import allocate_ascii_game_dir, unpack_or_stage, zip_install_size
from .archive_validation import check_downloads, local_zip_size
from .http_download import ProgressCallback, preserve_download
from .install_target import announce_install_target


@asynccontextmanager
async def staged_install(staging: Path, local_archive: str | None) -> AsyncIterator[list[Path] | None]:
    """Preserve work on pause or transport failure. Never remove a user's ZIP."""
    local = await asyncio.to_thread(local_source, local_archive, staging) if local_archive else None
    try:
        yield local
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if not preserve_download(exc):
            await asyncio.to_thread(shutil.rmtree, staging, True)
        raise


def local_source(archive: str, staging: Path) -> list[Path]:
    source = Path(archive)
    if source.resolve().is_relative_to(staging.resolve()):
        raise ValueError("Choose a ZIP outside the temporary download directory.")
    local_zip_size(source)
    return [source]


async def prepare_archive(
    files: list[Path], target_root: Path, title: str, game_id: str, *,
    store: str, label: str, local: bool, progress: ProgressCallback | None,
) -> tuple[Path, Path | None]:
    await asyncio.to_thread(check_downloads, label, game_id, files)
    if progress:
        await progress({"phase": "extracting"})
    game_dir, created_dir = await asyncio.to_thread(
        allocate_ascii_game_dir, target_root, title, game_id, store_name=store, display_label=label,
    )
    if local and created_dir is None:
        raise FileExistsError("The game folder already exists. Choose another location.")
    return game_dir, created_dir


def _destination(files: list[Path], game_dir: Path, staging: Path, size: int | None) -> Path:
    # A same-volume rename publishes a fresh ZIP install only once it is
    # complete. Existing games and external disks must be unpacked in place.
    if not size or len(files) != 1 or game_dir.exists():
        return game_dir
    staging.mkdir(parents=True, exist_ok=True)
    if staging.stat().st_dev != game_dir.parent.stat().st_dev:
        return game_dir
    stat = files[0].stat()
    partial = staging / f".extract-{stat.st_ino}-{stat.st_size}-{stat.st_mtime_ns}"
    if partial.is_symlink():
        raise ValueError("Invalid extraction directory.")
    return partial


async def unpack_install(
    files: list[Path], game_dir: Path, staging: Path, progress: ProgressCallback | None,
) -> None:
    size = await asyncio.to_thread(zip_install_size, files[0])
    dest = await asyncio.to_thread(_destination, files, game_dir, staging, size)
    await announce_install_target(progress, dest, size)
    await unpack_or_stage(files, dest, fallback_zip_encoding="cp932")
    if dest != game_dir:
        await asyncio.to_thread(dest.rename, game_dir)
        await announce_install_target(progress, game_dir, size)
    # Finish cancellable cleanup before the installer commits its marker.
    await asyncio.to_thread(shutil.rmtree, staging, True)
