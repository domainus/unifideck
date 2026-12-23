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
import sys
import threading
import zipfile
import zlib
from collections.abc import Awaitable, Callable
from pathlib import Path

from unifideck.core.safe_delete import foreign_installs_under, safe_rmtree
from unifideck.stores.shared.cli_install_helpers import terminate_process_tree
from unifideck.stores.shared.nsis_extract import (
    is_nsis_installer as _is_nsis_installer,
)
from unifideck.stores.shared.nsis_extract import (
    try_extract_nsis as _try_extract_nsis,
)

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
_SPLIT_VOLUME_RE = re.compile(
    r"(?:\.part\d+\.(?:rar|exe)|\.(?:7z|zip|rar)\.\d{3}|\.[rz]\d{2})$",
    re.IGNORECASE,
)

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


def ascii_dir_name(title: str, game_id: str) -> str:
    """Return an ASCII-only directory name safe for ANSI Windows engines under Proton.

    Engines like RPG Maker VX Ace (``RGSS301.dll``) open data archives using
    ANSI paths (CP1252 under an en_US Proton prefix). Non-ASCII characters in
    the install folder name — such as Japanese brackets ``【】`` or full-Japanese
    titles — turn into ``?`` and make the engine report corrupt/missing files.
    """
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", game_id).strip("_") or "game"
    ascii_title = re.sub(r"[^A-Za-z0-9 ._()-]+", " ", title)
    ascii_title = re.sub(r"\s+", " ", ascii_title).strip(" .-_")
    alnum_count = sum(ch.isalnum() for ch in ascii_title)
    if alnum_count >= 3:
        return f"{ascii_title} ({safe_id})"
    return safe_id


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
    fallback_zip_encoding: str | None = None,
) -> None:
    """Unpack *archive* into *dest*, dispatching on its magic bytes."""
    fmt = detect_format(archive)
    if fmt is None:
        raise RuntimeError(f"Unknown archive format: {archive.name}")
    await asyncio.to_thread(mkdir_p, dest)
    if fmt == _ARCH_ZIP:
        foreign = await asyncio.to_thread(_zip_needs_tool, archive)
        if not foreign:
            await _extract_zip_interruptible(
                archive, dest, fallback_encoding=fallback_zip_encoding,
            )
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


def _decode_zip_member_name(member: zipfile.ZipInfo, fallback_encoding: str | None) -> str:
    """Re-decode legacy non-UTF-8 zip entry names (e.g. Shift-JIS/CP932)."""
    if not fallback_encoding or (member.flag_bits & 0x800):
        return member.filename
    try:
        return member.filename.encode("cp437").decode(fallback_encoding)
    except UnicodeError:
        return member.filename


async def _extract_zip_interruptible(
    archive: Path,
    dest: Path,
    *,
    fallback_encoding: str | None = None,
) -> None:
    """Unpack a zip in a worker thread that cancellation can stop cleanly."""
    stop = threading.Event()
    task = asyncio.ensure_future(
        asyncio.to_thread(_extract_zip, archive, dest, stop, fallback_encoding),
    )
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        with contextlib.suppress(BaseException):
            await task
        raise


def _safe_zip_member_target(dest_root: Path, filename: str) -> Path:
    """Resolve *filename* under *dest_root*, rejecting Zip Slip traversal."""
    normalized = filename.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts:
        raise RuntimeError(f"Empty zip entry path: {filename!r}")
    if any(p == ".." or ":" in p for p in parts):
        raise RuntimeError(f"Unsafe zip entry path: {filename!r}")
    target = (dest_root.joinpath(*parts)).resolve()
    if not target.is_relative_to(dest_root):
        raise RuntimeError(f"Unsafe zip entry escapes target dir: {filename!r}")
    return target


def _already_extracted(target: Path, member: zipfile.ZipInfo) -> bool:
    """A partial or damaged entry must be rewritten, even if its size matches."""
    if not target.is_file() or target.stat().st_size != member.file_size:
        return False
    crc = 0
    with target.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            crc = zlib.crc32(chunk, crc)
    return crc == member.CRC


def _extract_zip_member(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    dest_root: Path,
    fallback_encoding: str | None,
) -> None:
    """Safely extract one zip member into *dest_root*."""
    name = (
        _decode_zip_member_name(member, fallback_encoding)
        if fallback_encoding and sys.version_info < (3, 11)
        else member.filename
    )
    if not name.strip("/\\"):
        return
    target = _safe_zip_member_target(dest_root, name)
    if member.is_dir() or name.endswith(("/", "\\")):
        target.mkdir(parents=True, exist_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if not _already_extracted(target, member):
        with zf.open(member, "r") as src, target.open("wb") as out:
            shutil.copyfileobj(src, out)
    unix_mode = (member.external_attr >> 16) & 0o777
    if unix_mode & 0o111:
        with contextlib.suppress(OSError):
            target.chmod(unix_mode | 0o600)


def _extract_zip(
    archive: Path,
    dest: Path,
    stop: threading.Event,
    fallback_encoding: str | None = None,
) -> None:
    """Extract member-by-member so *stop* is checked and Zip Slip is blocked."""
    dest_root = dest.resolve()
    open_kwargs: dict[str, object] = {}
    if fallback_encoding and sys.version_info >= (3, 11):
        open_kwargs["metadata_encoding"] = fallback_encoding
    with zipfile.ZipFile(archive, "r", **open_kwargs) as zf:  # type: ignore[call-overload]
        for member in zf.infolist():
            if stop.is_set():
                logger.info(
                    "%s zip extraction stopped early: %s", _LOG_PREFIX,
                    archive.name,
                )
                return
            _extract_zip_member(zf, member, dest_root, fallback_encoding)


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


def allocate_ascii_game_dir(
    target_dir: Path,
    title: str,
    game_id: str,
    *,
    store_name: str,
    display_label: str,
) -> tuple[Path, Path | None]:
    """Pick a free ASCII-safe game directory and note if it did not exist yet."""
    game_dir = free_game_dir(
        target_dir,
        ascii_dir_name(title, game_id),
        store_name=store_name,
        display_label=display_label,
        game_id=game_id,
    )
    return game_dir, (None if game_dir.exists() else game_dir)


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


def _is_split_volume_set(files: list[Path]) -> bool:
    """True when *files* are sibling parts of one multi-volume archive."""
    return len(files) > 1 and any(_SPLIT_VOLUME_RE.search(f.name) for f in files[1:])


async def _stage_one_file(
    src: Path,
    game_dir: Path,
    *,
    allow_nsis: bool,
    fallback_zip_encoding: str | None,
) -> None:
    """Extract *src* if it is a known archive (or single NSIS), else copy it."""
    fmt = await asyncio.to_thread(detect_format, src)
    if fmt is not None:
        await extract_archive(
            src, game_dir, fallback_zip_encoding=fallback_zip_encoding,
        )
        return
    if allow_nsis and await asyncio.to_thread(_is_nsis_installer, src):
        if await _try_extract_nsis(src, game_dir):
            return
    await asyncio.to_thread(mkdir_p, game_dir)
    await asyncio.to_thread(shutil.copy2, src, game_dir / src.name)


async def unpack_or_stage(
    files: list[Path],
    game_dir: Path,
    *,
    fallback_zip_encoding: str | None = None,
) -> None:
    """Extract archives (single, split-volume, multi-archive, or NSIS) or stage files."""
    if not files:
        await asyncio.to_thread(mkdir_p, game_dir)
        return
    if _is_split_volume_set(files):
        fmt = await asyncio.to_thread(detect_format, files[0])
        if fmt is not None:
            await extract_archive(
                files[0], game_dir, fallback_zip_encoding=fallback_zip_encoding,
            )
            return
    single = len(files) == 1
    for src in files:
        await _stage_one_file(
            src,
            game_dir,
            allow_nsis=single,
            fallback_zip_encoding=fallback_zip_encoding,
        )


__all__ = [
    "allocate_ascii_game_dir",
    "ascii_dir_name",
    "available_extractors",
    "detect_format",
    "discard_partial_extract",
    "extract_archive",
    "free_game_dir",
    "mkdir_p",
    "prepare_install_root",
    "sanitize_dir_name",
    "unpack_or_stage",
    "zip_install_size",
]
