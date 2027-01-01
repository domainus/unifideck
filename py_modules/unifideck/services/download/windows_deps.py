"""Suggest only known Winetricks verbs based on a game's own files."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan

PREFIX = "Winetricks: "
_VC = {"80": "2005", "90": "2008", "100": "2010", "110": "2012", "120": "2013", "140": "2022"}
_DLL = re.compile(rb"(?<![\w.])([a-z0-9_]{4,25}\.dll)\x00", re.I)
_DIRECTX = re.compile(r"d3dx9_(?:2[4-9]|3\d|4[0-3])|d3dcompiler_(?:42|43|46|47)")


def _verb(dll: str) -> str | None:
    name = dll.removesuffix(".dll")
    if re.fullmatch(r"mfc(?:42|140)u?", name):
        return name.removesuffix("u")
    vc = re.fullmatch(r"(?:msvcp|msvcr|vcruntime|concrt)(\d+)(?:_\d)?", name)
    if vc and vc[1] in _VC:
        return "vcrun" + _VC[vc[1]]
    if _DIRECTX.fullmatch(name):
        return name
    if re.fullmatch(r"(xaudio2|xapofx|x3daudio)_[0-7]", name):
        return "xact"
    return None


def _read(path: Path, limit: int = 65536) -> bytes:
    if path.is_symlink() or not path.is_file():
        return b""
    with path.open("rb") as stream:
        return stream.read(limit)


def _dotnet(exe: Path) -> str | None:
    config = _read(exe.with_suffix(exe.suffix + ".config")).lower().replace(b"\0", b"")
    if re.search(rb"""<supportedruntime\b[^>]*version\s*=\s*["']v4\.""", config):
        return "dotnet48"
    if re.search(rb"""<supportedruntime\b[^>]*version\s*=\s*["']v2\.""", config):
        return "dotnet35sp1"
    raw = _read(exe.with_suffix(".runtimeconfig.json"))
    if not raw:
        return None
    try:
        options = json.loads(raw)["runtimeOptions"]
        for lib in options.get("frameworks", [options.get("framework", {})]):
            major = lib.get("version", "").split(".")[0]
            if lib.get("name") == "Microsoft.WindowsDesktop.App" and major in {"6", "7", "8", "9", "10"}:
                return f"dotnetdesktop{major}"
    except (ValueError, AttributeError, TypeError, KeyError, RecursionError):
        pass
    return None


def _from_files(exe: Path, store: str) -> set[str]:
    from unifideck.launcher.proton.handlers.jp_compat import (
        find_host_jp_font,
        needs_japanese_locale,
    )

    data = _read(exe, 8 * 1024 * 1024)
    if not data.startswith(b"MZ"):
        return set()
    local = {child.name.lower() for child in exe.parent.iterdir() if child.is_file()}
    dlls = {match[1].decode().lower() for match in _DLL.finditer(data)}
    verbs = {verb for name in dlls - local if (verb := _verb(name))}
    # SoftDenchi loads MFC 140 in its own service, outside the game directory.
    if re.search(rb"sdwrap", data, re.I) and re.search(rb"soft-?denchi", data, re.I):
        verbs.add("mfc140")
    if runtime := _dotnet(exe):
        verbs.add(runtime)
    if needs_japanese_locale(exe, store) and not find_host_jp_font():
        verbs.add("fakejapanese")
    return verbs


def suggest(root: Path, store: str, exe_path: str | None, prefix: Path | None = None) -> str:
    """Include previously installed packages only on an explicit repair."""
    if not exe_path:
        return ""
    exe = root / exe_path
    if exe.suffix.lower() != ".exe" or not exe.resolve().is_relative_to(root.resolve()):
        return ""
    verbs = _from_files(exe, store)
    if prefix and verbs:
        verbs.difference_update(_read(prefix / "winetricks.log").decode(errors="ignore").splitlines())
    return PREFIX + ", ".join(sorted(verbs)) if verbs else ""


async def install(plan: ProtonLaunchPlan, prefix: Path, proposal: str) -> None:
    """The caller passes a server-generated proposal, never user-supplied verbs."""
    from unifideck.launcher.proton.compat.winetricks import _command
    from unifideck.launcher.proton.infrastructure.umu_runtime import run_umu_with_retry

    verbs = proposal.removeprefix(PREFIX).split(", ")
    command = await asyncio.to_thread(_command, plan, verbs, prefix)
    if command is None or isinstance(command, str):
        raise RuntimeError("Winetricks or cabextract unavailable")
    argv, env, attempts = command
    rc = await run_umu_with_retry(argv, env=env, timeout=300, max_attempts=attempts)
    if rc:
        raise RuntimeError(f"Winetricks failed with exit code {rc}")
