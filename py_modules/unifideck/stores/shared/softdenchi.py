"""Remove the SoftDenchi executable wrapper after a game is unpacked.

SoftDenchi's wrapping protection embeds the original Windows executable at the
end of a small loader, inside an ``SdW`` overlay.  Extracting that payload and
undoing the wrapper's optional patches lets the game start without the
SoftDenchi runtime service.  The format is the one handled by DenchiUnwrap;
this is a dependency-free implementation so it can run on the Steam Deck and
in the Millennium daemon without Wine or .NET.

The original loader is kept beside the cleaned executable as
``<name>.softdenchi``.  Unsupported or malformed wrappers leave the launch
target untouched so the existing runtime-install fallback still works.
"""
from __future__ import annotations

import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .softdenchi_format import (
    SoftDenchiError,
    _detect_wrapper,
    _Patch,
    _pe_info,
    _rva_to_offset,
    _WrapperConfig,
    _xor_region,
)

logger = logging.getLogger(__name__)

_PAYLOAD_GAP = 0x10000
_USE_EXE_ON_DISK = 0x40
_UNPATCH_ON_DISK = 0x100
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class SoftDenchiRemoval:
    """Outcome of checking one launch executable for a SoftDenchi wrapper."""

    exe_path: str
    removed: bool = False
    wrapper_version: str = ""
    original_exe: str = ""
    patched_files: tuple[str, ...] = ()
    reason: str = ""

    def marker_fields(self) -> dict[str, Any]:
        """Marker fields worth storing; empty when no wrapper was present."""
        if not self.wrapper_version and not self.removed:
            return {}
        fields: dict[str, Any] = {
            "softdenchi_removed": self.removed,
            "softdenchi_wrapper": self.wrapper_version,
        }
        if self.original_exe:
            fields["softdenchi_original_exe"] = self.original_exe
        if self.patched_files:
            fields["softdenchi_patched_files"] = list(self.patched_files)
        return fields



def _apply_patch(data: bytearray, patch: _Patch, offset: int) -> bool:
    """Undo one patch in-place; False means the initial bytes did not match."""
    read_length = patch.read_length
    if offset < 0 or offset + read_length > len(data):
        raise SoftDenchiError("SoftDenchi patch exceeds its target", wrapper_version="")
    chunk = bytearray(data[offset:offset + read_length])
    if bytes(chunk[:4]) != patch.patched_init:
        return False
    chunk[:4] = patch.orig_init
    if read_length > 4:
        _xor_region(chunk, 4, read_length - 4, patch.offset)
    data[offset:offset + read_length] = chunk
    return True


def _resolve_patch_target(
    root: Path,
    file_name: str,
    wrapper: Path,
) -> tuple[Path, str]:
    normalized = file_name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or _WINDOWS_DRIVE.match(normalized):
        raise SoftDenchiError("Unsafe SoftDenchi patch path", wrapper_version="")
    relative = PurePosixPath(normalized)
    if any(part == ".." for part in relative.parts):
        raise SoftDenchiError("Unsafe SoftDenchi patch path", wrapper_version="")
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise SoftDenchiError("Missing SoftDenchi patch target", wrapper_version="")
    if target == wrapper:
        raise SoftDenchiError("SoftDenchi patch targets its own wrapper", wrapper_version="")
    return target, relative.as_posix()


def _build_payload(
    wrapper_data: bytes,
    overlay: int,
    config: _WrapperConfig,
) -> tuple[bytearray, bool]:
    if config.flags & _USE_EXE_ON_DISK:
        raise SoftDenchiError(
            "SoftDenchi on-disk executable mode is not supported",
            wrapper_version=config.version,
        )
    payload_start = overlay + _PAYLOAD_GAP
    if payload_start >= len(wrapper_data):
        raise SoftDenchiError("SoftDenchi payload is missing", wrapper_version=config.version)
    payload = bytearray(wrapper_data[payload_start:])
    pe = _pe_info(bytes(payload))
    if pe is None:
        raise SoftDenchiError("SoftDenchi payload is not a PE32 executable",
                              wrapper_version=config.version)
    unpatch_on_disk = bool(config.flags & _UNPATCH_ON_DISK)
    main_patched = False
    for patch in config.patches:
        if patch.file_name:
            continue
        try:
            offset = patch.offset if unpatch_on_disk else _rva_to_offset(pe, patch.offset)
            if _apply_patch(payload, patch, offset):
                main_patched = True
        except SoftDenchiError as exc:
            raise SoftDenchiError(str(exc), wrapper_version=config.version) from exc
    if _pe_info(bytes(payload)) is None:
        raise SoftDenchiError("Unwrapped SoftDenchi payload is invalid",
                              wrapper_version=config.version)
    return payload, main_patched


def _apply_aux_patches(
    root: Path,
    wrapper: Path,
    config: _WrapperConfig,
) -> dict[Path, tuple[bytearray, str]]:
    updates: dict[Path, tuple[bytearray, str]] = {}
    for patch in config.patches:
        if not patch.file_name:
            continue
        target, display_name = _resolve_patch_target(root, patch.file_name, wrapper)
        if target not in updates:
            updates[target] = (bytearray(target.read_bytes()), display_name)
        data, _ = updates[target]
        try:
            _apply_patch(data, patch, patch.offset)
        except SoftDenchiError as exc:
            raise SoftDenchiError(str(exc), wrapper_version=config.version) from exc
    return {
        target: (data, display_name)
        for target, (data, display_name) in updates.items()
        if data != target.read_bytes()
    }


def _stage_temp(target: Path, data: bytes | bytearray, mode: int) -> Path:
    fd, raw_path = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".softdenchi-tmp", dir=target.parent,
    )
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.chmod(path, mode)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _atomic_write(target: Path, data: bytes, mode: int) -> None:
    temp = _stage_temp(target, data, mode)
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _commit_updates(
    wrapper: Path,
    original_wrapper: bytes,
    clean_payload: bytes,
    aux_updates: dict[Path, tuple[bytearray, str]],
    backup_path: Path | None,
) -> None:
    originals: dict[Path, tuple[bytes, int]] = {}
    updates: list[tuple[Path, bytes]] = [(wrapper, clean_payload)]
    for target, (aux_bytes, _) in aux_updates.items():
        updates.append((target, bytes(aux_bytes)))
    for target, _data in updates:
        mode = stat.S_IMODE(target.stat().st_mode)
        originals[target] = (target.read_bytes(), mode)
    if backup_path is not None:
        wrapper_mode = originals[wrapper][1]
        _atomic_write(backup_path, original_wrapper, wrapper_mode)

    staged: dict[Path, Path] = {}
    committed: list[Path] = []
    try:
        for target, data in updates:
            staged[target] = _stage_temp(target, data, originals[target][1])
        for target, temp in staged.items():
            os.replace(temp, target)
            committed.append(target)
    except OSError as exc:
        for target in reversed(committed):
            original_bytes, mode = originals[target]
            try:
                _atomic_write(target, original_bytes, mode)
            except OSError:
                logger.exception("[softdenchi] rollback failed for %s", target)
        raise SoftDenchiError(f"Could not install SoftDenchi-free executable: {exc}") from exc
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)


def _resolve_launch_paths(
    exe_path: str | Path,
    game_root: str | Path | None,
) -> tuple[Path, Path, Path]:
    requested = Path(exe_path)
    display_wrapper = requested if requested.is_absolute() else requested.resolve()
    resolved_wrapper = display_wrapper.resolve()
    display_root = Path(game_root) if game_root is not None else display_wrapper.parent
    if not display_root.is_absolute():
        display_root = display_root.resolve()
    root = display_root.resolve()
    if not display_wrapper.is_file():
        raise SoftDenchiError("SoftDenchi launch target is missing")
    if not resolved_wrapper.is_relative_to(root):
        raise SoftDenchiError("SoftDenchi launch target is outside the game directory")
    return display_wrapper, resolved_wrapper, root


def _rebuild_payload_and_patches(
    original_wrapper: bytes,
    config: _WrapperConfig,
    overlay: int,
    root: Path,
    resolved_wrapper: Path,
) -> tuple[bytes, bool, dict[Path, tuple[bytearray, str]]]:
    try:
        payload, main_patched = _build_payload(original_wrapper, overlay, config)
        aux_updates = _apply_aux_patches(root, resolved_wrapper, config)
    except SoftDenchiError as exc:
        raise SoftDenchiError(
            str(exc), wrapper_version=exc.wrapper_version or config.version,
        ) from None
    return bytes(payload), main_patched, aux_updates


def _removal_outcome(
    display_wrapper: Path,
    resolved_wrapper: Path,
    root: Path,
    config: _WrapperConfig,
    main_patched: bool,
    aux_updates: dict[Path, tuple[bytearray, str]],
    backup_path: Path | None,
) -> SoftDenchiRemoval:
    patched_files = (
        [resolved_wrapper.relative_to(root).as_posix()] if main_patched else []
    )
    patched_files.extend(display for _, display in aux_updates.values())
    logger.info(
        "[softdenchi] removed %s wrapper from %s%s",
        config.version,
        display_wrapper,
        f" ({len(aux_updates)} patched file(s))" if aux_updates else "",
    )
    return SoftDenchiRemoval(
        exe_path=str(display_wrapper),
        removed=True,
        wrapper_version=config.version,
        original_exe=str(backup_path) if backup_path is not None else "",
        patched_files=tuple(patched_files),
    )


def unwrap_softdenchi(
    exe_path: str | Path,
    *,
    game_root: str | Path | None = None,
    keep_backup: bool = True,
) -> SoftDenchiRemoval:
    """Replace *exe_path* with its embedded executable when wrapped.

    Raises :class:`SoftDenchiError` when a wrapper is detected but cannot be
    rebuilt safely.  A non-wrapped executable returns ``removed=False``.
    """
    display_wrapper, resolved_wrapper, root = _resolve_launch_paths(exe_path, game_root)
    original_wrapper = display_wrapper.read_bytes()
    detected = _detect_wrapper(original_wrapper)
    if detected is None:
        return SoftDenchiRemoval(exe_path=str(display_wrapper))

    config, overlay = detected
    payload, main_patched, aux_updates = _rebuild_payload_and_patches(
        original_wrapper, config, overlay, root, resolved_wrapper,
    )
    backup_path = (
        display_wrapper.with_name(display_wrapper.name + ".softdenchi")
        if keep_backup else None
    )
    _commit_updates(
        display_wrapper, original_wrapper, payload, aux_updates, backup_path,
    )
    return _removal_outcome(
        display_wrapper, resolved_wrapper, root, config, main_patched, aux_updates, backup_path,
    )


def remove_softdenchi_for_launch(
    game_root: str | Path,
    exe_path: str | Path,
) -> SoftDenchiRemoval:
    """Install-time wrapper: never fail an install on a malformed wrapper."""
    root = Path(game_root).resolve()
    raw_exe = Path(exe_path)
    wrapper = raw_exe if raw_exe.is_absolute() else root / raw_exe
    try:
        return unwrap_softdenchi(wrapper, game_root=root)
    except (SoftDenchiError, OSError) as exc:
        wrapper_version = exc.wrapper_version if isinstance(exc, SoftDenchiError) else ""
        logger.warning("[softdenchi] keeping wrapped launch target %s: %s", wrapper, exc)
        return SoftDenchiRemoval(
            exe_path=str(wrapper),
            removed=False,
            wrapper_version=wrapper_version,
            reason=str(exc),
        )
