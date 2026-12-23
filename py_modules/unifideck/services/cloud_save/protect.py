"""Local save snapshots before changes to a game's files or prefix."""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from unifideck.core.types.identifiers import validate_game_id, validate_store_id

from . import safety
from .iroh_save_paths import SaveTarget, mirror_glob_files, resolve_iroh_save_target

logger = logging.getLogger(__name__)


def _skip_links(directory: str, names: list[str]) -> set[str]:
    return {name for name in names if (Path(directory) / name).is_symlink()}


def _copy(target: SaveTarget, tmp: str) -> bool:
    if target.include_globs:
        return bool(mirror_glob_files(target.save_dir, tmp, target.include_globs))
    shutil.copytree(target.save_dir, tmp, dirs_exist_ok=True, ignore=_skip_links)
    return any(p.is_file() for p in Path(tmp).rglob("*"))


def _snapshot(target: SaveTarget, dest: Path) -> Path | None:
    """Publish only complete copies so failed repairs never evict a good backup."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        if not _copy(target, tmp):
            return None
        # Keep Unix-second ordering with the existing cloud snapshots while
        # distinguishing two local operations in the same second.
        stamp = time.time_ns()
        snapshot = dest / f"{stamp // 10**9}.{stamp % 10**9:09d}"
        Path(tmp).rename(snapshot)
    safety._rotate_backups(dest)
    return snapshot


def _protect(store: str, game_id: str, config: Any, cache: Any, title: str, install_path: str) -> Path | None:
    root = safety._backups_root()
    target = resolve_iroh_save_target(
        store, game_id, local_save_root=str(root.parent / "saves"), config=config,
        cache=cache, title=title, install_path=install_path,
    )
    if not target or not Path(target.save_dir).is_dir():
        return None
    src = Path(target.save_dir).resolve()
    if root.resolve().is_relative_to(src):
        raise ValueError("Save location contains the backup directory")
    snapshot = _snapshot(target, root / store / game_id)
    if snapshot:
        logger.info("[CloudSafety] Saved local snapshot at %s", snapshot)
    return snapshot


async def protect_saves(
    store: str, game_id: str, *, config: Any = None, cache: Any = None,
    title: str = "", install_path: str = "",
) -> Path | None:
    """Allow games without a known save location. Stop on a failed copy."""
    validate_store_id(store)
    validate_game_id(game_id)
    try:
        return await asyncio.to_thread(_protect, store, game_id, config, cache, title or "", install_path)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Save backup failed for {store}/{game_id}: {exc}") from exc
