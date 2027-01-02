"""Stdlib-only launcher routing for emulated RomM titles.

Reads the per-ROM install marker (``~/.local/share/unifideck/romm_installed/<id>.json``)
without importing ``stores/romm`` (which pulls in ``aiohttp``). Emulated titles
receive ``launch_backend="emulation"`` so the launcher runs EmuDeck's
pre-configured native emulator launcher instead of Proton/umu. PC titles
return ``None`` and fall through to Unifideck's standard Proton/native path.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from .platforms import RommPlatformSpec, resolve_platform_spec

logger = logging.getLogger(__name__)


def _default_markers_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "unifideck" / "romm_installed"


@dataclass(frozen=True)
class EmulationLaunchSpec:
    """Resolved launch descriptor for an installed emulated RomM title."""

    rom_id: str
    rom_path: Path
    work_dir: Path
    platform_slug: str
    platform_fs_slug: str
    spec: RommPlatformSpec


def read_romm_marker(game_id: str, *, markers_dir: Path | None = None) -> dict[str, object] | None:
    """Read a RomM install marker JSON file cleanly (stdlib only)."""
    safe_id = str(game_id).replace("/", "_").replace("\\", "_")
    path = (markers_dir or _default_markers_dir()).expanduser() / f"{safe_id}.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("[EmulationRouting] Failed reading marker %s: %s", path, exc)
        return None


def resolve_emulation_launch(
    game_id: str,
    *,
    exe_fallback: str = "",
    work_dir_fallback: str = "",
    markers_dir: Path | None = None,
) -> EmulationLaunchSpec | None:
    """Return an ``EmulationLaunchSpec`` for an emulated RomM title, else ``None``."""
    marker = read_romm_marker(game_id, markers_dir=markers_dir)
    if not marker or not marker.get("is_emulated"):
        return None
    slug = str(marker.get("platform_slug") or "")
    fs_slug = str(marker.get("platform_fs_slug") or "")
    spec = resolve_platform_spec(slug, fs_slug)
    if spec is None or spec.is_pc:
        return None
    rom_raw = str(marker.get("exe_path") or exe_fallback or "").strip()
    if not rom_raw:
        return None
    rom_path = Path(rom_raw).expanduser()
    work_raw = str(marker.get("install_path") or work_dir_fallback or rom_path.parent)
    return EmulationLaunchSpec(
        rom_id=str(marker.get("rom_id") or game_id),
        rom_path=rom_path,
        work_dir=Path(work_raw).expanduser(),
        platform_slug=slug,
        platform_fs_slug=fs_slug,
        spec=spec,
    )


def emulation_context(
    store: str,
    game_id: str,
    exe: str,
    work_dir: str,
    raw_options: str,
    app_id: int,
    plugin_dir: Path,
) -> object | None:
    """Build a ``LaunchContext`` for an emulated RomM title, or ``None`` for PC."""
    from unifideck.launcher.argv_options import env_overrides_from
    from unifideck.launcher.launch_flags import resolve_bypass_flag
    from unifideck.launcher.types.context import LaunchContext

    emu_spec = resolve_emulation_launch(
        game_id, exe_fallback=exe, work_dir_fallback=work_dir,
    )
    if emu_spec is None:
        return None
    return LaunchContext(
        store=store,
        game_id=game_id,
        exe_path=emu_spec.rom_path,
        work_dir=emu_spec.work_dir,
        plugin_dir=plugin_dir,
        raw_options=raw_options,
        env_overrides=env_overrides_from(raw_options),
        bypass_circuit_breaker=resolve_bypass_flag(raw_options, game_id, plugin_dir),
        steam_app_id=str(app_id) if app_id else None,
        launch_backend="emulation",
    )
