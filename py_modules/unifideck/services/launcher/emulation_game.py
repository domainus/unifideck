"""services/launcher/emulation_game.py — Launch emulated RomM games via EmuDeck.

Bypasses Proton/umu completely: runs pre-launch cloud save sync (RomM
``/api/saves`` + iroh), ensures the platform's EmuDeck launcher exists on
demand, executes the pre-configured EmuDeck launcher script with clean Steam
window identity, and runs post-exit cloud save sync.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from typing import TYPE_CHECKING

from unifideck.core.types import Result
from unifideck.core.types.events import Events
from unifideck.launcher.emulation.emudeck import EmuDeckManager
from unifideck.launcher.emulation.routing import EmulationLaunchSpec, resolve_emulation_launch

if TYPE_CHECKING:
    from unifideck.launcher.types.context import LaunchContext, RuntimeState

    from .service import LauncherService

logger = logging.getLogger(__name__)


def _build_env(ctx: LaunchContext) -> dict[str, str]:
    env = dict(os.environ)
    env.update(ctx.env_overrides)
    if ctx.steam_app_id:
        from unifideck.core.compat_bridge import to_unsigned
        from unifideck.steam.window_env import build_steam_window_env

        try:
            unsigned = to_unsigned(ctx.steam_app_id)
        except (TypeError, ValueError):
            unsigned = 0
        if unsigned:
            env.update(build_steam_window_env(unsigned, log_tag="launcher.emulation"))
    return env


async def _spawn_and_wait(
    svc: LauncherService,
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str],
) -> int:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    svc._active_subprocess = proc
    try:
        return await proc.wait()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError, ProcessLookupError):
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        raise
    finally:
        svc._active_subprocess = None


async def _sync_before_launch(svc: LauncherService, ctx: LaunchContext) -> None:
    if svc._cloud_svc is None:
        return
    with contextlib.suppress(Exception):
        await svc._cloud_svc.sync_down(ctx.store, ctx.game_id)


async def _sync_after_exit(svc: LauncherService, ctx: LaunchContext) -> None:
    if svc._cloud_svc is None:
        return
    with contextlib.suppress(Exception):
        await svc._cloud_svc.sync_up(ctx.store, ctx.game_id)


async def _prepare_emulation_argv(
    ctx: LaunchContext,
    state: RuntimeState,
) -> tuple[list[str], EmulationLaunchSpec]:
    launch_spec = resolve_emulation_launch(
        ctx.game_id,
        exe_fallback=str(ctx.exe_path),
        work_dir_fallback=str(ctx.work_dir),
    )
    if launch_spec is None:
        raise RuntimeError(f"Emulation metadata missing for {ctx.game_key}")
    if not launch_spec.rom_path.is_file():
        raise FileNotFoundError(f"ROM file not found: {launch_spec.rom_path}")

    emudeck = EmuDeckManager()
    if not emudeck.is_emulator_ready(launch_spec.spec):
        await emudeck.ensure_emulator(launch_spec.spec)
    argv = emudeck.build_launch_argv(launch_spec.spec, launch_spec.rom_path)
    if state.game_args:
        argv = [*argv, *state.game_args]
    return argv, launch_spec


async def run_emulation_game(
    svc: LauncherService,
    ctx: LaunchContext,
    state: RuntimeState,
) -> Result:
    """Launch an emulated RomM title through its EmuDeck launcher script."""
    try:
        argv, launch_spec = await _prepare_emulation_argv(ctx, state)
    except Exception as exc:
        logger.warning("[LauncherService] Emulation launch prep failed for %s: %s", ctx.game_key, exc)
        return Result(success=False, error=str(exc), error_code="emulation_prep_failed", store=ctx.store)

    await _sync_before_launch(svc, ctx)
    await svc._bus.emit(
        Events.GAME_LAUNCHED,
        store=ctx.store,
        game_id=ctx.game_id,
        title="",
        app_id=0,
    )
    rc = 1
    try:
        logger.info("[LauncherService] Launching emulated RomM title %s: %s", ctx.game_key, argv)
        rc = await _spawn_and_wait(
            svc,
            argv,
            cwd=str(launch_spec.work_dir),
            env=_build_env(ctx),
        )
    finally:
        await _sync_after_exit(svc, ctx)
        await svc._bus.emit(Events.GAME_STOPPED, store=ctx.store, game_id=ctx.game_id)

    state.game_exit_code = rc
    state.rc = rc
    if rc == 0:
        return Result(success=True, store=ctx.store)
    return Result(success=False, error=f"exit_{rc}", error_code=f"exit_{rc}", store=ctx.store)
