"""Translate managed Windows shortcuts at the Steam boundary on macOS."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from unifideck.utils.vdf_compat import parse_compat_tool, parse_global_default_compat_tool

from .games_map import UNIFIDECK_TAG, GameMapEntry, generate_app_id
from .write_guard import is_ours

DIRECT_STORES = frozenset({"dlsite", "itch", "gog", "jastusa", "gamevault", "selfhosted", "epic", "amazon"})


def mac_millennium() -> bool:
    return sys.platform == "darwin" and os.getenv("UNIFIDECK_RUNTIME") == "millennium"


def managed_game(key: str, row: GameMapEntry, launcher: str) -> bool:
    return (sys.platform == "darwin" and key.partition(":")[0] in DIRECT_STORES
            and bool(row.exe) and row.app_id == generate_app_id(launcher, key))


def select_tool(root: Path, app_id: int) -> str | None:
    tools = {p.parent.name for p in (root / "compatibilitytools.d").glob("notproton-*/run")
             if p.is_file() and os.access(p, os.X_OK)}
    if not tools:
        return None
    try:
        config = (root / "config/config.vdf").read_text()
    except OSError:
        return None
    current = parse_compat_tool(config, app_id & 0xffffffff)
    if current in tools:
        return current
    if current and not current.lower().startswith(("ge-proton", "proton", "notproton-")):
        return None
    default = parse_global_default_compat_tool(config)
    if default in tools:
        return default
    return max(tools, key=lambda name: (root / "compatibilitytools.d" / name / "run").stat().st_mtime)


def target(key: str, row: GameMapEntry, launcher: str) -> dict[str, str] | None:
    if not managed_game(key, row, launcher):
        return None
    exe = Path(row.exe)
    if (not exe.is_absolute() or not exe.is_file()
            or not row.work_dir or not exe.resolve().is_relative_to(Path(row.work_dir).resolve())):
        return None
    if not row.exe.lower().endswith(".exe"):
        from unifideck.stores.shared.launch_target import is_macho_header
        if not os.access(exe, os.X_OK):
            return None
        with exe.open("rb") as stream:
            if not is_macho_header(stream.read(4)):
                return None
        return {"exe": str(exe), "directory": str(exe.parent), "tool": ""}
    tool = select_tool(Path.home() / "Library/Application Support/Steam", row.app_id)
    if not tool:
        return None
    return {"exe": str(exe), "directory": str(exe.parent), "tool": tool}


def restore(data: dict[str, Any], games: dict[str, GameMapEntry], launcher: str) -> None:
    """Recover internal identity only for the recorded executable and generated ID."""
    by_id = {r.app_id: (key, r) for key, r in games.items() if r.app_id}
    for entry in data.get("shortcuts", {}).values():
        pair = by_id.get(entry.get("appid"))
        if not pair:
            continue
        key, row = pair
        if (managed_game(key, row, launcher)
                and entry.get("Exe") == f'"{row.exe}"'
                and not entry.get("LaunchOptions")
                and UNIFIDECK_TAG in (entry.get("tags") or {}).values()):
            entry.update(Exe=f'"{launcher}"', StartDir=f'"{row.work_dir}"',
                         LaunchOptions=key, ShortcutPath="")


def render(data: dict[str, Any], games: dict[str, GameMapEntry], launcher: str) -> dict[str, Any]:
    entries = data["shortcuts"].copy()
    for index, entry in entries.items():
        key = entry.get("LaunchOptions", "")
        row = games.get(key)
        if not row or row.app_id != entry.get("appid") or not is_ours(entry, launcher):
            continue
        plan = target(key, row, launcher)
        if plan:
            entries[index] = dict(entry, Exe=f'"{row.exe}"', StartDir=f'"{plan["directory"]}"',
                                  LaunchOptions="", ShortcutPath="")
    return {**data, "shortcuts": entries}


def compat_dir(app_id: int) -> Path:
    return Path.home() / "Library/Application Support/Steam/steamapps/compatdata" / str(app_id & 0xffffffff)


def _read_log_tail(folder: Path) -> str:
    with (folder / "notproton-run.log").open("rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - 32768))
        return stream.read().decode(errors="replace")


def session_report(key: str, config: Any = None) -> dict[str, Any] | None:
    """Expose only a bounded status summary. Runner logs can contain private launch arguments."""
    import re

    from unifideck.utils.paths import get_games_map_path

    from .games_map import parse_games_map

    try:
        game = parse_games_map(Path(get_games_map_path(config)).read_text()).get(key)
        if not game or not game.app_id or not game.exe.lower().endswith(".exe"):
            return None
        folder = compat_dir(game.app_id)
        log = _read_log_tail(folder)
        tail = log.rsplit("=== launching (", 1)[-1]
        exits = re.findall(r"^=== game exited status=(\d+),", tail, re.M)
        return {"exit": int(exits[-1]) if exits else None,
                "prefix": (folder / "pfx/drive_c").is_dir()}
    except (OSError, ValueError):
        return None


def repair_tool(app_id: int) -> Path | None:
    """Use only an existing NotProton prefix and its selected Steam tool."""
    folder = compat_dir(app_id)
    root = folder.parents[2]
    if not (folder / "notproton-build").is_file() or not (folder / "pfx/drive_c").is_dir():
        return None
    tool = select_tool(root, app_id)
    return root / "compatibilitytools.d" / tool / "run" if tool else None


def prefix_busy(app_id: int) -> bool:
    import subprocess
    runner = f"/notproton/launchers/{app_id & 0xffffffff}/"
    processes = subprocess.check_output(["/bin/ps", "-axo", "comm="], text=True, timeout=5)
    return runner in processes


async def _setup_env(app_id: int) -> dict[str, str]:
    tool = repair_tool(app_id)
    if not tool or await asyncio.to_thread(prefix_busy, app_id):
        raise RuntimeError("NotProton prefix unavailable or busy")
    folder = compat_dir(app_id)
    env = dict(os.environ, STEAM_COMPAT_DATA_PATH=str(folder),
               STEAM_COMPAT_CLIENT_INSTALL_PATH=str(folder.parents[2] / "Steam.AppBundle/Steam/Contents/MacOS"),
               STEAM_COMPAT_APP_ID=str(app_id & 0xffffffff))
    env["UNIFIDECK_NP_RUN"] = str(tool)
    env["WINEPREFIX"] = str(folder / "pfx")
    return env


async def run_installer(app_id: int, exe: Path, flags: list[str]) -> None:
    env = await _setup_env(app_id)
    await _run_helper([env["UNIFIDECK_NP_RUN"], "runinprefix", str(exe), *flags], env, exe.parent)


async def run_winetricks(app_id: int, verbs: list[str]) -> None:
    """Use the per-game CrossOver tools and the same NotProton loader as Steam."""
    env = await _setup_env(app_id)
    app = (await asyncio.to_thread(Path(__file__).resolve)).parents[4]
    script = app / "bin/winetricks"
    runner = Path.home() / "Library/Application Support/notproton/launchers" / str(app_id & 0xffffffff)
    bins = runner / "runner/bin"
    if not script.is_file() or not all((bins / name).is_file() for name in ("wineserver", "cabextract")):
        raise RuntimeError("Launch the game with NotProton first. Its repair tools are missing.")
    with tempfile.TemporaryDirectory() as temp:
        wine = Path(temp) / "wine"
        wine.write_text('#!/bin/sh\nexec "$UNIFIDECK_NP_RUN" runinprefix "$@"\n')
        wine.chmod(0o700)
        env.update(WINE=str(wine), WINE64=str(wine), WINESERVER=str(bins / "wineserver"),
                   PATH=os.pathsep.join([temp, str(bins), env.get("PATH", "")]))
        await _run_helper(["/bin/sh", str(script), "-q", *verbs], env, Path(temp))


async def _run_helper(argv: list[str], env: dict[str, str], cwd: Path) -> None:
    proc = await asyncio.create_subprocess_exec(
        *argv, env=env, cwd=cwd,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await asyncio.wait_for(proc.wait(), 240):
            raise RuntimeError("NotProton runtime installation failed")
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()
