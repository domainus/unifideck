"""Shared archive detection, extraction, and install-dir safety helpers.

Promoted from ``stores/gamevault/archive.py`` so GameVault, DLsite, and
JAST USA share one extraction ladder (stdlib zip, ``bsdtar``, ``7z``,
``unrar``) including self-extracting RAR/7z stubs (common for DLsite
multi-part ``.part1.exe`` + ``.part2.rar`` releases).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import threading
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from unifideck.core.safe_delete import foreign_installs_under, safe_rmtree
from unifideck.stores.shared.cli_install_helpers import terminate_process_tree

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[ArchiveExtract]"

_ARCH_ZIP = "zip"
_ARCH_RAR = "rar"
_ARCH_7Z = "7z"
_ARCH_LIBARCHIVE = "libarchive"

_HEAD_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\xfd7zXZ\x00", _ARCH_LIBARCHIVE),
    (b"\x28\xb5\x2f\xfd", _ARCH_LIBARCHIVE),
    (b"MSWIM\x00\x00\x00", _ARCH_LIBARCHIVE),
    (b"MSCF", _ARCH_LIBARCHIVE),
    (b"\x1f\x8b", _ARCH_LIBARCHIVE),
    (b"BZh", _ARCH_LIBARCHIVE),
)

_TAR_MAGIC_OFFSET = 257
_TAR_MAGIC = b"ustar"
_ISO_MAGIC_OFFSET = 0x8001
_ISO_MAGIC = b"CD001"

_EXTRACTORS: tuple[str, ...] = ("bsdtar", "7z", "unrar")
_SFX_SCAN_BYTES = 512 * 1024
_MAX_DIR_ATTEMPTS = 20

_STDLIB_ZIP_METHODS: frozenset[int] = frozenset(
    method
    for method in (
        zipfile.ZIP_STORED,
        zipfile.ZIP_DEFLATED,
        zipfile.ZIP_BZIP2,
        zipfile.ZIP_LZMA,
        getattr(zipfile, "ZIP_ZSTANDARD", None),
    )
    if method is not None
)


def mkdir_p(path: Path) -> None:
    """``mkdir -p``, as a named function so it can go to a thread."""
    path.mkdir(parents=True, exist_ok=True)


def prepare_install_root(install_path: str | None, default_root: Path) -> Path:
    """Expand and create the target install root (blocking; call via to_thread)."""
    root = Path(install_path).expanduser() if install_path else default_root
    root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_dir_name(title: str, fallback: str = "game") -> str:
    """Reduce a title to a filesystem-safe directory name."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip(" .")
    return cleaned or fallback


def available_extractors() -> tuple[str, ...]:
    """Which of :data:`_EXTRACTORS` are on PATH, in preference order."""
    return tuple(tool for tool in _EXTRACTORS if shutil.which(tool))


def detect_format(path: Path) -> str | None:
    """Detect archive format from magic bytes (including 7z/RAR SFX stubs)."""
    try:
        with path.open("rb") as fh:
            header = fh.read(8)
    except Exception:
        return None

    if header[:2] == b"PK":
        return _ARCH_ZIP
    if header[:3] == b"Rar":
        return _ARCH_RAR
    if header[:6] == b"7z\xbc\xaf'\x1c":
        return _ARCH_7Z
    for magic, fmt in _HEAD_MAGIC:
        if header.startswith(magic):
            return fmt
    if _magic_at(path, _TAR_MAGIC_OFFSET, _TAR_MAGIC):
        return _ARCH_LIBARCHIVE
    if _magic_at(path, _ISO_MAGIC_OFFSET, _ISO_MAGIC):
        return _ARCH_LIBARCHIVE
    return _detect_sfx_format(path)


def _detect_sfx_format(path: Path) -> str | None:
    """Scan the head of an SFX stub for embedded RAR or 7z signatures."""
    try:
        with path.open("rb") as fh:
            chunk = fh.read(_SFX_SCAN_BYTES)
    except OSError as exc:
        logger.warning(
            "%s could not scan %s for an SFX signature: %s",
            _LOG_PREFIX, path.name, exc,
        )
        return None
    if b"Rar!\x1a\x07" in chunk:
        return _ARCH_RAR
    if b"7z\xbc\xaf'\x1c" in chunk:
        return _ARCH_7Z
    return None


def _magic_at(path: Path, offset: int, magic: bytes) -> bool:
    """Whether *magic* sits at *offset*. A short file simply does not match."""
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            return fh.read(len(magic)) == magic
    except OSError:
        return False


async def extract_archive(
    archive: Path,
    dest: Path,
    *,
    extract_with_tool: Callable[[Path, Path, str], Awaitable[None]] | None = None,
) -> None:
    """Unpack *archive* into *dest*, dispatching on its magic bytes."""
    fmt = detect_format(archive)
    if fmt is None:
        raise RuntimeError(f"Unknown archive format: {archive.name}")
    await asyncio.to_thread(mkdir_p, dest)
    if fmt == _ARCH_ZIP:
        foreign = await asyncio.to_thread(_zip_needs_tool, archive)
        if not foreign:
            await _extract_zip_interruptible(archive, dest)
            return
        logger.info(
            "%s %s uses zip compression method(s) %s the stdlib cannot read; "
            "extracting with an external tool",
            _LOG_PREFIX, archive.name, sorted(foreign),
        )
    runner = extract_with_tool or _extract_with_tool
    await runner(archive, dest, fmt)


def zip_install_size(archive: Path) -> int | None:
    """Bytes a zip unpacks to, from its central directory. None otherwise."""
    if detect_format(archive) != _ARCH_ZIP:
        return None
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            total = sum(info.file_size for info in zf.infolist())
    except (OSError, zipfile.BadZipFile) as exc:
        logger.info("%s no unpacked size for %s: %s", _LOG_PREFIX, archive.name, exc)
        return None
    return total or None


def _zip_needs_tool(archive: Path) -> frozenset[int]:
    """Compression methods in *archive* the stdlib ``zipfile`` cannot decode."""
    with zipfile.ZipFile(archive, "r") as zf:
        return frozenset(
            info.compress_type
            for info in zf.infolist()
            if info.compress_type not in _STDLIB_ZIP_METHODS
        )


async def _extract_zip_interruptible(archive: Path, dest: Path) -> None:
    """Unpack a zip in a worker thread that cancellation can stop cleanly."""
    stop = threading.Event()
    task = asyncio.ensure_future(
        asyncio.to_thread(_extract_zip, archive, dest, stop),
    )
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        with contextlib.suppress(BaseException):
            await task
        raise


def _extract_zip(archive: Path, dest: Path, stop: threading.Event) -> None:
    """Extract member-by-member so *stop* is checked between files."""
    with zipfile.ZipFile(archive, "r") as zf:
        for member in zf.infolist():
            if stop.is_set():
                logger.info(
                    "%s zip extraction stopped early: %s", _LOG_PREFIX,
                    archive.name,
                )
                return
            zf.extract(member, str(dest))


def _command_for(tool: str, archive: Path, dest: Path) -> list[str]:
    if tool == "bsdtar":
        return ["bsdtar", "-xf", str(archive), "-C", str(dest)]
    if tool == "unrar":
        return ["unrar", "x", "-y", str(archive), str(dest) + "/"]
    return ["7z", "x", str(archive), f"-o{dest}", "-y"]


async def _extract_with_tool(archive: Path, dest: Path, fmt: str) -> None:
    """Try each available extractor in turn until one succeeds."""
    tried: list[str] = []
    # For RAR (especially multi-part SFX .part1.exe + .part2.rar), try unrar
    # and 7z alongside bsdtar because some libarchive builds reject SFX/RAR5.
    tools = ("unrar", "7z", "bsdtar") if fmt == _ARCH_RAR else _EXTRACTORS
    for tool in tools:
        if tool == "unrar" and fmt != _ARCH_RAR:
            continue
        if not shutil.which(tool):
            continue
        tried.append(tool)
        proc = await asyncio.create_subprocess_exec(
            *_command_for(tool, archive, dest),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await proc.communicate()
        except BaseException:
            await terminate_process_tree(proc, _LOG_PREFIX)
            raise
        if proc.returncode == 0:
            return
        logger.warning(
            "%s %s failed on %s: %s",
            _LOG_PREFIX, tool, archive.name,
            stderr.decode(errors="replace")[:200],
        )

    if not tried:
        raise RuntimeError(
            f"No tool available to extract {fmt} "
            f"(looked for: {', '.join(tools)})",
        )
    raise RuntimeError(
        f"Could not extract {archive.name} ({fmt}); tried {', '.join(tried)}",
    )


def free_game_dir(
    target_dir: Path,
    dir_name: str,
    *,
    store_name: str,
    display_label: str,
    game_id: str,
) -> Path:
    """Pick a directory under *target_dir* that no other store's install owns."""
    first = target_dir / dir_name
    for attempt in range(_MAX_DIR_ATTEMPTS):
        if attempt == 0:
            candidate = first
        elif attempt == 1:
            candidate = target_dir / f"{dir_name} ({display_label})"
        else:
            candidate = target_dir / f"{dir_name} ({display_label} {attempt})"
        foreign = foreign_installs_under(
            candidate, owner_key=f"{store_name}:{game_id}",
        )
        if not foreign:
            return candidate
        logger.warning(
            "[%s] %s holds install(s) for %s; trying next name",
            display_label, candidate, ", ".join(sorted(foreign)),
        )
    logger.error(
        "[%s] no free directory near %s after %d tries; using it anyway",
        display_label, first, _MAX_DIR_ATTEMPTS,
    )
    return first


async def discard_partial_extract(
    game_dir: Path | None,
    *,
    store_name: str,
    game_id: str,
) -> None:
    """Remove a directory created during an interrupted install if still ours."""
    if game_dir is None:
        return
    foreign = await asyncio.to_thread(
        foreign_installs_under, game_dir,
        owner_key=f"{store_name}:{game_id}",
    )
    if foreign:
        logger.warning(
            "[%s] leaving cancelled extract at %s: now holds %s",
            store_name, game_dir, ", ".join(sorted(foreign)),
        )
        return
    await asyncio.to_thread(safe_rmtree, game_dir)


async def unpack_or_stage(files: list[Path], game_dir: Path) -> None:
    """Extract *files[0]* into *game_dir* when it is a known archive, else copy."""
    primary = files[0]
    fmt = await asyncio.to_thread(detect_format, primary)
    if fmt is not None:
        await extract_archive(primary, game_dir)
        return
    await asyncio.to_thread(mkdir_p, game_dir)
    for src in files:
        await asyncio.to_thread(shutil.copy2, src, game_dir / src.name)


__all__ = [
    "available_extractors",
    "detect_format",
    "discard_partial_extract",
    "extract_archive",
    "free_game_dir",
    "mkdir_p",
    "sanitize_dir_name",
    "unpack_or_stage",
    "zip_install_size",
]
