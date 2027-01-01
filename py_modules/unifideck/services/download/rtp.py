"""Publisher RTP installers shared across games, installed per Proton prefix."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, NamedTuple

from . import windows_deps


class Package(NamedTuple):
    filename: str
    sha256: str
    installer: str = ""
    data: str = ""


# https://www.rpgmakerweb.com/run-time-package. New payloads require fresh consent.
PACKAGES = {
    "VX Ace": Package(
        "RPGVXAce_RTP.zip",
        "7e93d0ead93a686218b7c671bf099ef42f09f536083bd0b2f0fa6423a39fc19b",
        "RTP100/Setup.exe",
        "RTP100/Setup-1.bin",
    ),
    "VX": Package(
        "vx_rtp102e.zip",
        "8c82c02c876391d9585934454a629748d71b421c4957ada1dff8dc4b013ce403",
        "RPGVX_RTP/Setup.exe",
    ),
    "XP": Package(
        "xp_rtp104e.exe",
        "b3bd20ad7f413b40ac233aafd2e061de1dc429c2eadb59d0b3157ba3c47f16b2",
    ),
    "2000": Package(
        "rpg2000_rtp_installer.exe",
        "ec82b92da65ca6fdb2d3df25dfbcd7f2bb716e4fe63a079e8e5e396e91fa5e29",
    ),
    "2003": Package(
        "rpg2003_rtp_installer.zip",
        "ddd519b50a22a2a95beeb831d29f7d7d92ae6263f953491163b446b808b66863",
        "rpg2003_rtp_installer.exe",
    ),
}
LEGACY = "2000/2003"


def detect(root: Path) -> str | None:
    """An archive alone can be self-contained. Check explicit RTP requests."""
    for base, dirs, files in os.walk(root):
        folder = Path(base)
        if len(folder.relative_to(root).parts) >= 3:
            dirs.clear()
        dirs[:] = [d for d in dirs if d.lower() not in {"audio", "graphics", "movies", "www", "node_modules"}]
        result = _folder_engine(folder, files)
        if result:
            return result
    return None


def _folder_engine(folder: Path, files: list[str]) -> str | None:
    names = {name.lower(): name for name in files}
    for name in ("game.ini", "rpg_rt.ini"):
        if name not in names:
            continue
        ini = folder / names[name]
        if ini.is_symlink() or not ini.is_file():
            continue
        with ini.open("rb") as stream:
            raw = stream.read(65536)
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "ascii", "ignore")
        result = _read_engine(text, name, names)
        if result:
            return result
    return None


def _read_engine(text: str, name: str, names: dict[str, str]) -> str | None:
    settings = dict(re.findall(r"(?m)^[ \t]*(\w+)[ \t]*=[ \t]*([^;\r\n]*)", text.lower()))
    if name == "rpg_rt.ini" and "rpg_rt.ldb" in names:
        return None if settings.get("fullpackageflag", "").strip() in {"1", "true"} else LEGACY
    if any(settings.get(k, "").strip() == "standard" for k in ("rtp1", "rtp2", "rtp3")):
        return "XP"
    return {"rpgvxace": "VX Ace", "rpgvx": "VX"}.get(settings.get("rtp", "").strip())


def cache() -> Path:
    return Path.home() / ".local/share/unifideck/cache/rtp"


def consent(package: Package) -> Path:
    return cache() / (package.sha256 + ".accepted")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _download_package(package: Package, work: Path, archive: Path) -> None:
    request = urllib.request.Request(
        "https://assets.rpgmakerweb.com/" + package.filename,
        headers={"User-Agent": "OpenAI File Downloader, XaiImageApiFetch/1.0"},
    )
    tmp = work / package.filename
    with urllib.request.urlopen(request, timeout=45) as response, tmp.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            if output.tell() + len(chunk) > 210_000_000:
                raise ValueError("Unexpected RTP download size")
            output.write(chunk)
    if _digest(tmp) != package.sha256:
        raise ValueError("RTP checksum mismatch")
    tmp.replace(archive)


def installer(package: Package, work: Path) -> Path:
    """Verify cached files too. Only extract pinned installer files."""
    archive = cache() / package.filename
    if not consent(package).is_file():
        raise PermissionError("RTP license not accepted")
    if not archive.is_file() or _digest(archive) != package.sha256:
        _download_package(package, work, archive)
    if not package.installer:
        return archive
    with zipfile.ZipFile(archive) as bundle:
        for member in (package.installer, package.data):
            if member:
                with bundle.open(member) as src, (work / Path(member).name).open("wb") as dst:
                    shutil.copyfileobj(src, dst)
    return work / Path(package.installer).name


_pending: dict[str, asyncio.Future[bool]] = {}
_busy: set[str] = set()


def answer(key: str, edition: str, accepted: bool) -> bool:
    future = _pending.get(f"{key}:{edition}")
    if not future or future.done():
        return False
    future.set_result(accepted is True)
    return True


async def _ask(item: Any, edition: str, refresh: Any) -> bool:
    key = f"{item.store}:{item.game_id}:{edition}"
    future = _pending[key] = asyncio.get_running_loop().create_future()
    try:
        item.phase_message = "rtp-license:" + edition
        await refresh(item)
        return await asyncio.wait_for(future, timeout=120)
    except TimeoutError:
        return False
    finally:
        _pending.pop(key, None)
        item.phase_message = ""


async def after_warmup(item: Any, refresh: Any, exe_path: str | None = None) -> None:
    from unifideck.launcher.proton.infrastructure.prefix_layout import game_prefix_root

    if not item.install_path:
        return
    root = Path(item.install_path)
    edition = await asyncio.to_thread(detect, root)
    proposal = await asyncio.to_thread(windows_deps.suggest, root, item.store, exe_path, game_prefix_root(item.game_id))
    for name in (edition, proposal):
        if not name:
            continue
        item.runtime_pending = True
        if name == LEGACY:
            return
        package = PACKAGES.get(name)
        accepted = package is not None and await asyncio.to_thread(consent(package).is_file)
        if not accepted and not await _ask(item, name, refresh):
            return
        item.phase_message = "rtp-install:" + name
        try:
            await refresh(item)
            await install(item.store, item.game_id, root, item.steam_app_id, name, tool=item.proton_tool)
            item.runtime_pending = False
        finally:
            item.phase_message = ""


def _remember_acceptance(package: Package) -> None:
    cache().mkdir(parents=True, exist_ok=True)
    consent(package).touch()


async def _install_rtp(store: str, game_id: str, root: Path, app_id: int, tool: str | None,
                       edition: str, repair: bool) -> None:
    from unifideck.launcher.proton.infrastructure.prefix_layout import game_prefix_root
    from unifideck.services.shortcut.notproton import compat_dir, mac_millennium

    package = PACKAGES[edition]
    prefix = compat_dir(app_id) / "pfx" if mac_millennium() else game_prefix_root(game_id)
    marker = prefix / (".unifideck-rtp-" + package.sha256)
    if not repair and await asyncio.to_thread(marker.is_file):
        return
    await asyncio.to_thread(_remember_acceptance, package)
    with tempfile.TemporaryDirectory(dir=cache()) as tmp:
        exe = await asyncio.to_thread(installer, package, Path(tmp))
        await _run(store, game_id, root, app_id, tool, exe, edition)
    await asyncio.to_thread(marker.touch)


async def install(store: str, game_id: str, root: Path, app_id: int, edition: str, *,
                  tool: str | None = None, repair: bool = False) -> None:
    from unifideck.launcher.proton.infrastructure.prefix_layout import game_prefix_root

    if game_id in _busy:
        raise RuntimeError("Prefix setup already running")
    _busy.add(game_id)
    try:
        from unifideck.services.shortcut.notproton import mac_millennium, run_winetricks
        if edition.startswith(windows_deps.PREFIX):
            if mac_millennium():
                await run_winetricks(app_id, edition.removeprefix(windows_deps.PREFIX).split(", "))
                return
            plan = await asyncio.to_thread(_plan, store, game_id, root, app_id, tool)
            await windows_deps.install(plan, game_prefix_root(game_id), edition)
            return
        await _install_rtp(store, game_id, root, app_id, tool, edition, repair)
    finally:
        _busy.discard(game_id)


def _plan(store: str, game_id: str, root: Path, app_id: int, tool: str | None) -> Any:
    from unifideck.launcher.proton import find_python_3_10_plus
    from unifideck.launcher.proton.prefix_setup import _build_plan, _decide_proton
    from unifideck.services.download.prefix_warmup import _build_launch_context, _user_session_env

    ctx, state = _build_launch_context(store, game_id, root, tool, app_id)
    python = find_python_3_10_plus()
    return _build_plan(ctx, state, python, _decide_proton(ctx, state, python), _user_session_env())


async def _run(store: str, game_id: str, root: Path, app_id: int, tool: str | None,
               exe: Path, edition: str) -> None:
    from unifideck.launcher.proton.infrastructure.setup_env import build_setup_env
    from unifideck.launcher.proton.infrastructure.umu_runtime import run_umu_with_retry

    flags = ["/S"] if edition in {"2000", "2003"} else ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
    from unifideck.services.shortcut.notproton import mac_millennium, run_installer
    if mac_millennium():
        await run_installer(app_id, exe, flags)
        return
    plan = await asyncio.to_thread(_plan, store, game_id, root, app_id, tool)
    argv = [str(plan.python_bin), str(plan.umu_wrapper), str(exe), *flags]
    if await run_umu_with_retry(argv, env=build_setup_env(plan), cwd=exe.parent, timeout=240, max_attempts=1):
        raise RuntimeError("RPG Maker runtime installer failed")
