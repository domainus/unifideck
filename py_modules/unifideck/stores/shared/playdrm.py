"""Remove DLsite PlayDRM wrapping after a game is unpacked.

PlayDRM wraps games in Enigma Protector.  The launcher is an Enigma Virtual
Box (EVB) application whose ``package.json`` names the protected game exe.
The public ``enigma-rs`` unpacker recovers the original game executable and any
embedded files.  This module keeps the launcher untouched, replaces the
protected game exe with the recovered one, and records the metadata needed by
the launcher-side registry bridge for AliceSoft ``Setup.ini`` packages.

The original protected executable is kept as ``<name>.playdrm``.  Unsupported
packages and helper failures leave the install untouched so existing launch
fallbacks still work.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLAYDRM_META_NAME = ".unifideck_playdrm.json"
_ENIGMA_ENV = "UNIFIDECK_ENIGMA_RS"
_TIMEOUT_ENV = "UNIFIDECK_PLAYTDRM_TIMEOUT"
_DEFAULT_TIMEOUT_S = 900.0
_SETUP_SCAN_DEPTH = 3
_PRUNED_SETUP_DIRS = frozenset({
    "data", "movie", "manual", "dll", "savedata", "__pycache__", ".git",
})
_SETUP_ASSIGNMENT_RE = re.compile(
    r'^\s*#?\s*(srcdir|dstdir|regdir)\s*=\s*"([^"]*)"',
    re.IGNORECASE | re.MULTILINE,
)
_SETUP_REGISTRY_BLOCK_RE = re.compile(
    r"^\s*#registry\s*\{\s*(.*?)^\s*\}",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_SETUP_ENTRY_RE = re.compile(r'^\s*([A-Za-z0-9_]+)\s*=\s*"([^"]*)"', re.MULTILINE)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class PlayDRMError(RuntimeError):
    """A detected PlayDRM package could not be unpacked safely."""


@dataclass(frozen=True)
class PlayDRMRemoval:
    """Outcome of checking a game folder for a PlayDRM wrapper."""

    exe_path: str
    removed: bool = False
    launcher: str = ""
    license_id: str = ""
    license_title: str = ""
    original_exe: str = ""
    unpacked_files: tuple[str, ...] = ()
    setup_file: str = ""
    reason: str = ""

    def marker_fields(self) -> dict[str, Any]:
        """Marker fields worth storing; empty when no PlayDRM was detected."""
        if not self.removed and not self.license_id:
            return {}
        fields: dict[str, Any] = {
            "playdrm_removed": self.removed,
        }
        if self.launcher:
            fields["playdrm_launcher"] = self.launcher
        if self.license_id:
            fields["playdrm_license_id"] = self.license_id
        if self.license_title:
            fields["playdrm_license_title"] = self.license_title
        if self.original_exe:
            fields["playdrm_original_exe"] = self.original_exe
        if self.unpacked_files:
            fields["playdrm_unpacked_files"] = list(self.unpacked_files)
        if self.setup_file:
            fields["playdrm_setup_file"] = self.setup_file
        return fields


def _host_can_run(candidate: Path) -> bool:
    """Return True when *candidate* is executable by this host."""
    if not (candidate.is_file() and os.access(candidate, os.X_OK)):
        return False
    if sys.platform.startswith("darwin"):
        try:
            with candidate.open("rb") as stream:
                if stream.read(4) == b"\x7fELF":
                    return False
        except OSError:
            return False
    return True


def _resolve_helper(helper: str | Path | None) -> Path | None:
    if helper is not None:
        candidate = Path(helper).expanduser()
        return candidate if _host_can_run(candidate) else None
    override = os.environ.get(_ENIGMA_ENV, "").strip()
    if override:
        candidate = Path(override).expanduser()
        return candidate if _host_can_run(candidate) else None
    candidates: list[Path] = []
    try:
        from unifideck.core.paths import resolve_plugin_dir

        candidates.append(resolve_plugin_dir(start=Path(__file__)) / "bin" / "enigma-rs")
    except Exception as exc:
        logger.debug("[playdrm] plugin helper lookup failed: %s", exc)
    candidates.extend((
        Path.home() / ".local" / "bin" / "enigma-rs",
        Path("/usr/local/bin/enigma-rs"),
    ))
    for candidate in candidates:
        if _host_can_run(candidate):
            return candidate
    return None


def _timeout_seconds(timeout: float | None) -> float:
    if timeout is not None:
        return max(1.0, float(timeout))
    raw = os.environ.get(_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            logger.warning("[playdrm] ignoring invalid %s=%r", _TIMEOUT_ENV, raw)
    return _DEFAULT_TIMEOUT_S


@contextmanager
def _unpacked_copy(
    helper: Path,
    source_exe: Path,
    timeout: float,
) -> Iterator[tuple[Path, Path]]:
    """Yield ``(unpacked_exe, unpack_dir)`` for a temporary copy of *source_exe*."""
    with tempfile.TemporaryDirectory(prefix="unifideck-playdrm-") as raw_dir:
        work = Path(raw_dir)
        copied = work / source_exe.name
        shutil.copy2(source_exe, copied)
        try:
            proc = subprocess.run(
                [str(helper), str(copied)],
                cwd=str(work),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PlayDRMError(f"enigma-rs failed for {source_exe.name}: {exc}") from exc
        unpack_dir = work / "unpack"
        unpacked = unpack_dir / source_exe.name
        if proc.returncode != 0 or not unpacked.is_file():
            lines = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = lines[-1] if lines else f"exit {proc.returncode}"
            raise PlayDRMError(
                f"enigma-rs could not unpack {source_exe.name}: {detail}",
            )
        yield unpacked, unpack_dir


def _read_playdrm_config(unpack_dir: Path) -> dict[str, Any] | None:
    try:
        raw = (unpack_dir / "package.json").read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    playdrm_data = data.get("playdrm") if isinstance(data, dict) else None
    if not isinstance(playdrm_data, dict) or not playdrm_data.get("licenseId"):
        return None
    return playdrm_data


def _as_launcher(candidate: Path, root: Path) -> Path | None:
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if (
        resolved.is_file()
        and resolved.suffix.lower() == ".exe"
        and resolved.is_relative_to(root)
    ):
        return resolved
    return None


def _launcher_candidates(root: Path, exe_path: str | Path) -> list[Path]:
    resolved_root = root.resolve()
    candidates: list[Path] = [Path(exe_path)]
    if (resolved_root / "data").is_dir():
        candidates.extend(
            child for child in sorted(resolved_root.iterdir())
            if child.suffix.lower() == ".exe"
        )
    for dirpath, dirs, files in os.walk(resolved_root):
        try:
            depth = len(Path(dirpath).relative_to(resolved_root).parts)
        except ValueError:
            continue
        if depth > 4:
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d.lower() not in _PRUNED_SETUP_DIRS)
        candidates.extend(
            Path(dirpath) / fname for fname in files if fname.lower() == "startup.exe"
        )
    found: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = _as_launcher(candidate, resolved_root)
        if resolved is not None and resolved not in seen:
            seen.add(resolved)
            found.append(resolved)
    return found


def _resolve_exec_path(launcher: Path, root: Path, raw: str) -> Path | None:
    normalized = raw.strip().replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or _WINDOWS_DRIVE_RE.match(normalized)
    ):
        return None
    try:
        candidate = (launcher.parent / normalized).resolve()
    except OSError:
        return None
    if (
        candidate == launcher
        or not candidate.is_file()
        or not candidate.is_relative_to(root.resolve())
    ):
        return None
    return candidate


def _write_atomic(target: Path, data: bytes, mode: int) -> None:
    fd, raw_path = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".playdrm-tmp", dir=target.parent,
    )
    temp = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.chmod(temp, mode)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _evb_relpaths(unpack_dir: Path, source_name: str) -> tuple[Path, ...]:
    result: list[Path] = []
    for path in sorted(unpack_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(unpack_dir)
        if rel.as_posix() == source_name:
            continue
        if not rel.parts or any(part in ("", ".", "..") or ":" in part for part in rel.parts):
            raise PlayDRMError(f"Unsafe PlayDRM extracted path: {rel}")
        result.append(rel)
    return tuple(result)


def _install_evb_files(
    unpack_dir: Path,
    relpaths: tuple[Path, ...],
    destination: Path,
) -> tuple[str, ...]:
    written: list[str] = []
    destination.mkdir(parents=True, exist_ok=True)
    for rel in relpaths:
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(unpack_dir / rel, target)
            written.append(rel.as_posix())
    return tuple(written)


def _replace_main_exe(
    target: Path,
    unpacked: bytes,
    original: bytes,
    mode: int,
) -> str:
    backup = target.with_name(target.name + ".playdrm")
    if not backup.exists():
        _write_atomic(backup, original, mode)
    _write_atomic(target, unpacked, mode)
    return str(backup)


def _decode_setup_ini(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp932", "replace")


def _setup_registry_section(text: str) -> dict[str, str]:
    block = _SETUP_REGISTRY_BLOCK_RE.search(text)
    if block is None:
        return {}
    return dict(_SETUP_ENTRY_RE.findall(block.group(1)))


def parse_setup_ini_registry(setup_ini: str | Path) -> dict[str, Any] | None:
    """Build the registry map for an AliceSoft ``Setup.ini`` package."""
    path = Path(setup_ini)
    try:
        text = _decode_setup_ini(path)
    except OSError:
        return None
    assignments = dict(_SETUP_ASSIGNMENT_RE.findall(text))
    srcdir = assignments.get("srcdir", "").strip()
    regdir = assignments.get("regdir", "").strip("\\")
    if not srcdir or not regdir:
        return None
    try:
        source = (path.parent / srcdir).resolve()
    except OSError:
        return None
    if not source.is_dir():
        return None
    win_source = "Z:" + str(source).replace("/", "\\").rstrip("\\") + "\\"
    entries: dict[str, str] = {}
    for name, value in _setup_registry_section(text).items():
        resolved = value.replace("%dstdir%", win_source).replace("%srcdir%", win_source)
        if resolved:
            entries[name] = resolved
    if not entries:
        return None
    return {
        "srcdir": srcdir,
        "regdir": regdir,
        "source_dir": str(source),
        "registry": entries,
    }


def _iter_setup_inis(root: Path) -> Iterator[Path]:
    for dirpath, dirs, files in os.walk(root):
        try:
            depth = len(Path(dirpath).relative_to(root).parts)
        except ValueError:
            continue
        if depth >= _SETUP_SCAN_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = sorted(d for d in dirs if d.lower() not in _PRUNED_SETUP_DIRS)
        for fname in sorted(files):
            if fname.lower() == "setup.ini":
                yield Path(dirpath) / fname


def _setup_info_for(root: Path, main_exe: Path) -> tuple[Path, dict[str, Any]] | None:
    for setup_ini in _iter_setup_inis(root):
        parsed = parse_setup_ini_registry(setup_ini)
        if parsed is None:
            continue
        source = Path(parsed["source_dir"])
        if main_exe.resolve().is_relative_to(source):
            return setup_ini, parsed
    return None


def _write_setup_file(
    root: Path,
    main_exe: Path,
    license_id: str,
    license_title: str,
    setup: tuple[Path, dict[str, Any]] | None,
) -> str:
    if setup is None:
        return ""
    setup_ini, parsed = setup
    payload = {
        "schema": 1,
        "license_id": license_id,
        "license_title": license_title,
        "setup_ini": setup_ini.relative_to(root).as_posix(),
        "registry_root": parsed["regdir"],
        "registry": parsed["registry"],
    }
    target = main_exe.parent / PLAYDRM_META_NAME
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _write_atomic(target, encoded, 0o644)
    return str(target)


def _finish_removal(
    root: Path,
    launcher: Path,
    main_exe: Path,
    license_id: str,
    license_title: str,
    backup: str,
    written: tuple[str, ...],
) -> PlayDRMRemoval:
    setup_file = _write_setup_file(
        root, main_exe, license_id, license_title, _setup_info_for(root, main_exe),
    )
    logger.info(
        "[playdrm] removed %s wrapper from %s%s",
        license_id or "PlayDRM",
        main_exe,
        f" ({len(written)} EVB file(s))" if written else "",
    )
    return PlayDRMRemoval(
        exe_path=str(main_exe),
        removed=True,
        launcher=str(launcher),
        license_id=license_id,
        license_title=license_title,
        original_exe=backup,
        unpacked_files=written,
        setup_file=setup_file,
    )


def _dedrm_main_exe(
    root: Path,
    launcher: Path,
    main_exe: Path,
    license_id: str,
    license_title: str,
    helper: Path,
    timeout: float,
) -> PlayDRMRemoval:
    original = main_exe.read_bytes()
    mode = stat.S_IMODE(main_exe.stat().st_mode)
    with _unpacked_copy(helper, main_exe, timeout) as (unpacked_path, unpack_dir):
        unpacked = unpacked_path.read_bytes()
        if unpacked == original:
            raise PlayDRMError("enigma-rs returned an unchanged executable")
        relpaths = _evb_relpaths(unpack_dir, unpacked_path.name)
        backup = _replace_main_exe(main_exe, unpacked, original, mode)
        written = _install_evb_files(unpack_dir, relpaths, main_exe.parent)
    return _finish_removal(
        root, launcher, main_exe, license_id, license_title, backup, written,
    )


def _remove_wrapper(
    root: Path,
    exe_path: Path,
    helper: Path,
    timeout: float,
) -> PlayDRMRemoval:
    for launcher in _launcher_candidates(root, exe_path):
        try:
            with _unpacked_copy(helper, launcher, timeout) as (_unpacked, unpack_dir):
                playdrm_data = _read_playdrm_config(unpack_dir)
        except PlayDRMError as exc:
            logger.debug("[playdrm] %s is not a PlayDRM launcher: %s", launcher, exc)
            continue
        if playdrm_data is None:
            continue
        license_id = str(playdrm_data.get("licenseId") or "")
        license_title = str(playdrm_data.get("licenseTitle") or "")
        exec_path = str(playdrm_data.get("execPath") or "")
        main_exe = _resolve_exec_path(launcher, root, exec_path)
        if main_exe is None:
            return PlayDRMRemoval(
                exe_path=str(exe_path),
                launcher=str(launcher),
                license_id=license_id,
                license_title=license_title,
                reason="PlayDRM execPath is missing or outside the game directory",
            )
        try:
            return _dedrm_main_exe(
                root, launcher, main_exe, license_id, license_title, helper, timeout,
            )
        except (OSError, PlayDRMError) as exc:
            logger.warning("[playdrm] keeping wrapped launch target %s: %s", main_exe, exc)
            return PlayDRMRemoval(
                exe_path=str(exe_path),
                launcher=str(launcher),
                license_id=license_id,
                license_title=license_title,
                reason=str(exc),
            )
    return PlayDRMRemoval(exe_path=str(exe_path))


def remove_playdrm_for_launch(
    game_root: str | Path,
    exe_path: str | Path,
    *,
    helper: str | Path | None = None,
    timeout: float | None = None,
) -> PlayDRMRemoval:
    """Install-time wrapper: never fail an install on a malformed PlayDRM package."""
    raw_root = Path(game_root)
    raw_exe = Path(exe_path)
    try:
        root = raw_root.resolve()
    except OSError:
        root = raw_root
    resolved_helper = _resolve_helper(helper)
    if resolved_helper is None:
        return PlayDRMRemoval(exe_path=str(raw_exe), reason="enigma-rs helper not found")
    if not root.is_dir():
        return PlayDRMRemoval(exe_path=str(raw_exe), reason="game directory is missing")
    try:
        return _remove_wrapper(root, raw_exe, resolved_helper, _timeout_seconds(timeout))
    except Exception as exc:
        logger.warning("[playdrm] dedrm skipped for %s: %s", root, exc)
        return PlayDRMRemoval(exe_path=str(raw_exe), reason=str(exc))
