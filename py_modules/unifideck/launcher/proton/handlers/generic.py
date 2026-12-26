from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from unifideck.launcher.frontend_bridge import launcher_toast
from unifideck.launcher.proton.handlers.jp_compat import (
    apply_jp_locale_env,
    ensure_jp_font_links,
    find_newly_installed_exe,
    installer_scan_roots,
    is_windows_installer_exe,
    maybe_toast_dlsite_serial,
    promote_installed_exe,
    snapshot_prefix_exes,
)
from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan
from unifideck.launcher.proton.infrastructure.game_exit import finish_game_run
from unifideck.launcher.proton.infrastructure.umu_runtime import run_umu_with_retry
from unifideck.launcher.proton.infrastructure.wineserver_reap import prefix_wine_pids
from unifideck.launcher.wine_registry import (
    merge_sections,
    read_sections,
    registry_is_writable,
)

logger = logging.getLogger(__name__)

_RGSS_ARCHIVE_SUFFIXES = (".rgss3a", ".rgss2a", ".rgssad")
_WINE_D3D_SECTION = r"Software\\Wine\\Direct3D"
_DISABLE_XALIA_STORES = frozenset({"dlsite", "jastusa", "dmm"})


def _raw_exe_env(plan: ProtonLaunchPlan) -> dict[str, str]:
    """Build the launch env for raw-exe titles, disabling Xalia when needed.

    Proton 11 enables ``xalia.exe`` (the Win32 accessibility/gamepad helper) by
    default. On RPG Maker (RGSS) and Japanese Win32 indie/VN titles (DLsite /
    JAST USA), pressing Back/Select on Steam Deck activates Xalia's overlay
    window, which ``gamescope_window_tagger`` tags with ``STEAM_GAME`` so
    Gamescope switches focus to a solid gray overlay over the game. Setting
    ``PROTON_USE_XALIA=0`` (via ``setdefault`` so explicit user overrides win)
    prevents ``xalia.exe`` from starting.
    """
    env = dict(plan.env)
    if (
        plan.context.store in _DISABLE_XALIA_STORES
        or _is_rgss_game(plan.context.exe_path)
    ):
        env.setdefault("PROTON_USE_XALIA", "0")
    apply_jp_locale_env(env, plan)
    return env


def _dir_has_rgss_files(directory: Path) -> bool:
    """Return True if ``directory`` contains an RGSS archive or RGSS runtime DLL."""
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        low = entry.name.lower()
        if low.endswith(_RGSS_ARCHIVE_SUFFIXES):
            return True
        if low.startswith("rgss") and low.endswith(".dll"):
            return True
    return False


def _is_rgss_game(exe_path: Path) -> bool:
    """Detect RPG Maker XP/VX/VX Ace (RGSS1/2/3) titles next to ``exe_path``."""
    game_dir = exe_path.parent
    if not game_dir.is_dir():
        return False
    if _dir_has_rgss_files(game_dir):
        return True
    system_dir = game_dir / "System"
    return system_dir.is_dir() and _dir_has_rgss_files(system_dir)


def _ensure_rgss_gdi_renderer(plan: ProtonLaunchPlan) -> None:
    """Set Wine's Direct3D renderer to ``no3d`` for RGSS (RPG Maker) games.

    RGSS1/2/3 titles use windowed DirectDraw primary-surface blits. Under
    Wine's default OpenGL ``wined3d`` backend, those blits target ``GL_FRONT``
    without ``glXSwapBuffers``, which Gamescope/XWayland does not composite —
    producing a solid gray 640x480 window even though the game is running.
    ``renderer=no3d`` routes DirectDraw through GDI/XPutImage so every frame
    commits cleanly to Gamescope. Respects any explicit ``renderer`` already
    present in the prefix's ``user.reg``.
    """
    if not _is_rgss_game(plan.context.exe_path):
        return
    live_pids = len(prefix_wine_pids(plan.prefix_path))
    if not registry_is_writable(plan.prefix_path, live_pids):
        return
    existing = read_sections(plan.prefix_path, (_WINE_D3D_SECTION,)).get(_WINE_D3D_SECTION)
    if existing and '"renderer"=' in existing.lower():
        return
    if existing:
        section_text = existing.rstrip("\n") + '\n"renderer"="no3d"\n'
    else:
        section_text = f'\n[{_WINE_D3D_SECTION}]\n"renderer"="no3d"\n'
    if merge_sections(plan.prefix_path, {_WINE_D3D_SECTION: section_text}):
        logger.info(
            "[launcher.proton.generic] RGSS game detected (%s); set "
            "Direct3D renderer=no3d in prefix=%s",
            plan.context.exe_path.name, plan.prefix_path,
        )
def _read_amazon_fuel_args(work_dir: Path) -> list[str]:
    """Parse ``Main.Args`` from an Amazon ``fuel.json`` (launch params).

    Amazon ships a ``fuel.json`` in the install dir describing the
    launch command + args. Mirrors staging: strip ``//`` comments
    (fuel.json sometimes has them), read ``Main.Args``. Returns ``[]``
    on any problem — the exe still launches, just without extra args.
    """
    fuel = Path(work_dir) / "fuel.json"
    if not fuel.is_file():
        return []
    try:
        import json
        import re
        raw = fuel.read_text(encoding="utf-8", errors="replace")
        content = re.sub(r"//.*$", "", raw, flags=re.MULTILINE)
        data = json.loads(content)
        args = (data.get("Main") or {}).get("Args") or []
        return [str(a) for a in args]
    except Exception:
        logger.warning(
            "[launcher.proton.generic] fuel.json parse failed at %s", fuel,
        )
        return []
async def _gog_launch(plan: ProtonLaunchPlan) -> int:
    """GOG Windows launch — delegated to the GOG compat orchestrator.

    The orchestrator handles language, the Galaxy stub, the GOG
    redistributable/script setup (``gog_setup``), Comet, NVAPI, and the
    broken-launcher-stub fallback. GOG *native* games (start.sh) never
    reach here — they go through ``launch_native``.
    """
    from unifideck.launcher.proton.compat.gog import run_gog_launch
    return await run_gog_launch(plan)

async def _amazon_launch(plan: ProtonLaunchPlan) -> int:

    """Amazon launch."""
    # The prefix's Windows locale used to be applied here. It is store-
    # agnostic, so it moved to ``proton.dispatch`` and now runs for every
    # store instead of the three that happened to have grown a copy.
    # Amazon has no game-level language setting of its own — nile takes no
    # ``--lang`` — so the prefix locale is the whole of it for this store.
    #
    # Amazon games launch by running the resolved exe directly through
    # umu — matching staging. ``nile launch`` was the wrong port: nile
    # manages its own wine binary + install manifest and exits rc=1
    # here. fuel.json's ``Main.Args`` carry any required launch params.
    work_dir = plan.context.work_dir or plan.context.exe_path.parent
    fuel_args = _read_amazon_fuel_args(work_dir)
    cwd: Path | None = (
        plan.context.exe_path.parent
        if plan.context.exe_path.parent.is_dir()
        else None
    )
    argv: list[str] = []
    argv.extend([
        str(plan.python_bin),
        str(plan.umu_wrapper),
        str(plan.context.exe_path),
    ])
    argv.extend(fuel_args)
    argv.extend(plan.state.game_args)
    logger.info(
        "[launcher.proton.generic] Amazon direct exe launch: %s "
        "(fuel_args=%d)",
        plan.context.exe_path, len(fuel_args),
    )
    return await run_umu_with_retry(
        argv, env=plan.env, cwd=cwd, on_start=plan.on_process_start,
    )
def _prepare_raw_exe_launch(plan: ProtonLaunchPlan) -> None:
    """Apply RGSS GDI renderer, JP font links, and DLsite serial reminders."""
    _ensure_rgss_gdi_renderer(plan)
    ensure_jp_font_links(plan)
    maybe_toast_dlsite_serial(plan)


async def _raw_exe_launch(plan: ProtonLaunchPlan) -> int:
    """Raw exe launch."""
    logger.info(
        "[launcher.proton.generic] raw exe launch: %s", plan.context.exe_path,
    )
    _prepare_raw_exe_launch(plan)
    is_installer = is_windows_installer_exe(
        plan.context.exe_path, plan.context.store,
    )
    before_exes = (
        snapshot_prefix_exes(installer_scan_roots(plan))
        if is_installer
        else set()
    )
    cwd: Path | None = None
    if plan.context.exe_path.parent.is_dir():
        cwd = plan.context.exe_path.parent
    argv: list[str] = [
        str(plan.python_bin),
        str(plan.umu_wrapper),
        str(plan.context.exe_path),
        *plan.state.game_args,
    ]
    plan = replace(plan, env=_raw_exe_env(plan))
    rc = await run_umu_with_retry(
        argv, env=plan.env, cwd=cwd, on_start=plan.on_process_start,
    )
    if is_installer and rc == 0:
        new_exe = find_newly_installed_exe(installer_scan_roots(plan), before_exes)
        if new_exe is not None:
            promote_installed_exe(plan, new_exe)
    return finish_game_run(plan, rc)


async def generic_launch(plan: ProtonLaunchPlan) -> int:
    """Generic launch."""
    store = plan.context.store
    if store == "gog":
        launcher_toast(
            "toasts.launcher.startingGogGame",
            i18n_title_key="toasts.header.gog",
            game_title=plan.context.game_key,
        )
        rc = await _gog_launch(plan)
    elif store == "amazon":
        launcher_toast(
            "toasts.launcher.startingAmazonGame",
            i18n_title_key="toasts.header.amazon",
            game_title=plan.context.game_key,
        )
        rc = await _amazon_launch(plan)
    else:
        return await _raw_exe_launch(plan)
    return finish_game_run(plan, rc)
