"""Direct NSIS Windows installer extraction helper via ``7z``."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path

from unifideck.core.safe_delete import safe_rmtree
from unifideck.stores.shared.cli_install_helpers import terminate_process_tree

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[NsisExtract]"
_SCAN_BYTES = 512 * 1024
_NSIS_MAGIC = b"NullsoftInst"
_INSTALLER_EXE_RE = re.compile(r"(?:unins|setup|install)", re.IGNORECASE)


def is_nsis_installer(path: Path) -> bool:
    """True when *path* is a Windows PE containing a Nullsoft (NSIS) header."""
    if path.suffix.lower() != ".exe":
        return False
    try:
        with path.open("rb") as fh:
            chunk = fh.read(_SCAN_BYTES)
    except OSError:
        return False
    return _NSIS_MAGIC in chunk


def _has_playable_exe(directory: Path) -> bool:
    """True if *directory* holds a non-installer ``.exe`` outside ``$PLUGINSDIR``."""
    for exe in directory.rglob("*.exe"):
        if any(part.startswith("$") for part in exe.relative_to(directory).parts):
            continue
        if not _INSTALLER_EXE_RE.search(exe.stem):
            return True
    return False


def _move_nsis_payload(tmp_dir: Path, game_dir: Path) -> None:
    """Move extracted NSIS files into *game_dir*, skipping ``$PLUGINSDIR``."""
    game_dir.mkdir(parents=True, exist_ok=True)
    for child in tmp_dir.iterdir():
        if child.name.startswith("$"):
            continue
        dest = game_dir / child.name
        if dest.exists():
            safe_rmtree(dest)
        shutil.move(str(child), str(dest))


async def try_extract_nsis(exe: Path, game_dir: Path) -> bool:
    """Unpack a single-file NSIS installer via ``7z`` if it yields a game exe."""
    if not shutil.which("7z"):
        return False
    tmp_dir = exe.parent / f".nsis_extract_{exe.stem}"
    await asyncio.to_thread(tmp_dir.mkdir, parents=True, exist_ok=True)
    try:
        proc = await asyncio.create_subprocess_exec(
            "7z", "x", str(exe), f"-o{tmp_dir}", "-y",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            await proc.communicate()
        except BaseException:
            await terminate_process_tree(proc, _LOG_PREFIX)
            raise
        if proc.returncode != 0:
            return False
        if not await asyncio.to_thread(_has_playable_exe, tmp_dir):
            return False
        await asyncio.to_thread(_move_nsis_payload, tmp_dir, game_dir)
        logger.info("%s unpacked NSIS installer %s directly", _LOG_PREFIX, exe.name)
        return True
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
