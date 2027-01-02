"""DLsite launch handler — apply pending PlayDRM Setup.ini registry keys.

A removed PlayDRM package may still need the registry view normally written
by its vendor installer (AliceSoft ``Setup.ini``).  The dedrm step writes that
registry map next to the unpacked game exe as ``.unifideck_playdrm.json``.
This handler imports it once per prefix through ``regedit /S`` and then runs
the normal generic raw-exe launch.
"""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan

logger = logging.getLogger(__name__)

_META_NAME = ".unifideck_playdrm.json"
_MARKER_NAME = ".unifideck_playdrm_setup"
_REGEDIT_PATH = "C:\\windows\\temp\\unifideck-playdrm.reg"


def _find_metadata(plan: ProtonLaunchPlan) -> Path | None:
    current = plan.context.exe_path.parent
    for _ in range(4):
        candidate = current / _META_NAME
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def _load_metadata(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    if not isinstance(data.get("registry_root"), str) or not isinstance(data.get("registry"), dict):
        return None
    return data


def _escape_reg(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", " ")


def _build_registry_text(metadata: dict[str, Any]) -> str:
    root = str(metadata["registry_root"]).strip("\\")
    lines = ["Windows Registry Editor Version 5.00", "", f"[HKEY_CURRENT_USER\\{root}]"]
    registry: dict[str, Any] = metadata["registry"]
    for key in sorted(registry):
        lines.append(f'"{_escape_reg(str(key))}"="{_escape_reg(str(registry[key]))}"')
    return "\r\n".join(lines) + "\r\n"


def _write_registry_file(prefix: Path, text: str) -> Path:
    from unifideck.launcher.proton.infrastructure.prefix_layout import resolve_drive_c

    drive_c = resolve_drive_c(prefix) or (prefix / "drive_c")
    temp_dir = drive_c / "windows" / "temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    path = temp_dir / "unifideck-playdrm.reg"
    path.write_bytes(codecs.BOM_UTF16_LE + text.encode("utf-16-le"))
    return path


async def _import_registry(
    plan: ProtonLaunchPlan,
    metadata: dict[str, Any],
    text: str,
    digest: str,
) -> bool:
    from unifideck.launcher.proton.infrastructure.setup_run import run_setup_exe

    prefix = Path(plan.prefix_path)
    marker = prefix / _MARKER_NAME
    await asyncio.to_thread(_write_registry_file, prefix, text)
    ok = await run_setup_exe(
        plan,
        "regedit",
        ["/S", _REGEDIT_PATH],
        timeout_s=30,
        label="playdrm_registry",
    )
    if ok:
        with contextlib.suppress(OSError):
            marker.write_text(digest, encoding="utf-8")
        logger.info(
            "[dlsite] applied PlayDRM registry for %s (%d value(s))",
            plan.context.game_key,
            len(metadata["registry"]),
        )
    else:
        logger.warning(
            "[dlsite] PlayDRM registry import failed for %s",
            plan.context.game_key,
        )
    return ok


async def ensure_playdrm_registry(plan: ProtonLaunchPlan) -> bool:
    """Import the package registry map once per prefix; never break launching."""
    try:
        metadata_path = _find_metadata(plan)
        if metadata_path is None:
            return True
        metadata = _load_metadata(metadata_path)
        if metadata is None:
            logger.warning("[dlsite] ignoring unreadable %s", metadata_path)
            return True
        text = _build_registry_text(metadata)
        prefix = Path(plan.prefix_path)
        marker = prefix / _MARKER_NAME
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with contextlib.suppress(OSError):
            if marker.read_text(encoding="utf-8") == digest:
                return True
        return await _import_registry(plan, metadata, text, digest)
    except Exception:
        logger.exception("[dlsite] PlayDRM registry setup failed")
        return False


async def dlsite_launch(plan: ProtonLaunchPlan) -> int:
    """Apply PlayDRM registry metadata, then run the normal DLsite launch."""
    from unifideck.launcher.proton.handlers.generic import generic_launch

    await ensure_playdrm_registry(plan)
    return await generic_launch(plan)
