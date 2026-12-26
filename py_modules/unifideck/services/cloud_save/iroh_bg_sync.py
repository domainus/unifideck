"""Proactive background P2P auto-sync over Iroh for all installed games.

Extends idle auto-sync beyond tracked native Steam games to every installed
Unifideck game (DLsite, JAST USA, FANZA/DMM, GOG, Epic, itch.io, etc.):

- Uses a single ``iroh.get_metrics()`` IPC call per pass to inspect remote
  saves across all games without an N×1 per-game query storm.
- Self-heals the ``unifideck-iroh`` daemon if enabled and unexpectedly stopped.
- Auto-pulls remote updates while idle whenever local has no saves or the
  sync record confirms ``cloud_newer``.
- Retries any failed post-stop pushes queued in ``_pending_iroh_pushes`` and
  auto-seeds local saves that have not yet been published to the shared doc.
- Never touches a currently running or actively syncing game, and never
  overwrites ``conflict`` or ``local_newer`` when remote saves already exist.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from .iroh_steam_games import load_tracked_steam_games

logger = logging.getLogger(__name__)

_INTERNAL_IROH_STORES = frozenset({"unifideck-playtime"})


def _library_cache_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "unifideck" / "library_cache.json"


def load_installed_library_games(path: Path | None = None) -> list[tuple[str, str]]:
    """Return ``[(store, store_game_id), ...]`` for installed library games."""
    cache_path = path or _library_cache_path()
    try:
        if not cache_path.is_file():
            return []
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    libraries = raw.get("libraries") if isinstance(raw, dict) else None
    if not isinstance(libraries, dict):
        return []
    installed: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for store_key, entries in libraries.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            pair = _installed_pair(store_key, entry)
            if pair is not None and pair not in seen:
                seen.add(pair)
                installed.append(pair)
    return installed


def _installed_pair(store_key: str, entry: Any) -> tuple[str, str] | None:
    if not isinstance(entry, dict) or not entry.get("installed"):
        return None
    store = str(entry.get("store") or store_key or "").strip()
    game_id = str(entry.get("store_game_id") or "").strip()
    if not store or not game_id or store in _INTERNAL_IROH_STORES:
        return None
    if not entry.get("install_path") and not entry.get("exe_path"):
        return None
    return (store, game_id)


async def fetch_remote_save_index(iroh: Any) -> dict[tuple[str, str], float]:
    """Build ``{(store, game_id): updated_at}`` from a single ``/metrics`` call."""
    try:
        metrics = await iroh.get_metrics()
    except Exception as exc:
        logger.debug("[IrohBgSync] metrics probe failed: %s", exc)
        return {}
    raw_games = metrics.get("games") if isinstance(metrics, dict) else None
    if not isinstance(raw_games, list):
        return {}
    index: dict[tuple[str, str], float] = {}
    for entry in raw_games:
        if not isinstance(entry, dict):
            continue
        store = str(entry.get("store") or "").strip()
        game_id = str(entry.get("game_id") or "").strip()
        if not store or not game_id or store in _INTERNAL_IROH_STORES:
            continue
        try:
            updated_at = float(entry.get("updated_at") or 0.0)
        except (TypeError, ValueError):
            updated_at = 0.0
        index[(store, game_id)] = updated_at
    return index


def _is_busy(svc: Any, store: str, game_id: str) -> bool:
    if store == "steam" and game_id in getattr(svc, "_running_steam_apps", set()):
        return True
    if (store, game_id) in getattr(svc, "_running_games", set()):
        return True
    return bool(svc.is_syncing(store, game_id))


async def _retry_pending_pushes(svc: Any) -> int:
    pending: set[tuple[str, str]] = getattr(svc, "_pending_iroh_pushes", set())
    if not pending or not svc.auto_sync_enabled("up"):
        return 0
    pushed = 0
    for store, game_id in list(pending):
        if _is_busy(svc, store, game_id):
            continue
        if not svc.iroh_active_for(store, game_id):
            continue
        res = await svc.sync_up(store, game_id, auto=True)
        if res.success:
            pending.discard((store, game_id))
            pushed += 1
    return pushed


async def _maybe_pull_remote(
    svc: Any,
    strat: Any,
    store: str,
    game_id: str,
    remote_ts: float,
    *,
    has_local: bool,
) -> int:
    if not has_local:
        res = await svc.sync_down(store, game_id, force=False)
        return 1 if res.success else 0
    info = {"has_saves": True, "timestamp": remote_ts}
    verdict_val = await strat.sync_verdict(game_id, info)
    if verdict_val != "cloud_newer":
        return 0
    res = await svc.sync_down(store, game_id, force=False)
    return 1 if res.success else 0


async def _sync_one_idle_game(
    svc: Any,
    store: str,
    game_id: str,
    remote_ts: float | None,
    *,
    allow_pull: bool,
    allow_seed_push: bool,
) -> tuple[int, int]:
    """Inspect and auto-sync one idle game; returns ``(pulled, pushed)``."""
    strat = svc._get_iroh_strategy(store)
    local_dir = strat.get_local_save_dir(game_id)
    if not local_dir:
        return (0, 0)
    has_local = await asyncio.to_thread(strat._has_local_saves, game_id, local_dir)

    if remote_ts is not None:
        if not allow_pull:
            return (0, 0)
        pulled = await _maybe_pull_remote(
            svc, strat, store, game_id, remote_ts, has_local=has_local,
        )
        return (pulled, 0)

    if allow_seed_push and has_local and store != "steam":
        res = await svc.sync_up(store, game_id, auto=True)
        return (0, 1 if res.success else 0)
    return (0, 0)


async def _maybe_pull_idle_steam_game(svc: Any, app_id: str) -> bool:
    strat = svc._get_iroh_strategy("steam")
    try:
        info = await strat.get_cloud_save_info(app_id)
    except Exception as exc:
        logger.debug("[IrohBgSync] idle steam probe failed for %s: %s", app_id, exc)
        return False
    if not info or not info.get("has_saves"):
        return False
    verdict_val = await strat.sync_verdict(app_id, info)
    local_dir = strat.get_local_save_dir(app_id)
    if verdict_val == "cloud_newer" or (verdict_val is None and local_dir):
        res = await svc.sync_down("steam", app_id, force=False)
        return bool(res.success)
    return False


async def sync_idle_steam_games_only(svc: Any) -> int:
    """Pull remote iroh updates for tracked native Steam games not running."""
    if not svc.iroh_client().is_active() or not svc.auto_sync_enabled("down"):
        return 0
    tracked = await asyncio.to_thread(load_tracked_steam_games)
    pulled = 0
    for app_id in tracked:
        if _is_busy(svc, "steam", app_id):
            continue
        if await _maybe_pull_idle_steam_game(svc, app_id):
            pulled += 1
    return pulled


async def _collect_idle_candidates() -> list[tuple[str, str]]:
    tracked_steam = await asyncio.to_thread(load_tracked_steam_games)
    installed_lib = await asyncio.to_thread(load_installed_library_games)
    candidates: list[tuple[str, str]] = [("steam", app_id) for app_id in tracked_steam]
    seen = set(candidates)
    for pair in installed_lib:
        if pair not in seen:
            seen.add(pair)
            candidates.append(pair)
    return candidates


async def _ensure_iroh_ready(iroh: Any) -> bool:
    if iroh.is_enabled() and not await iroh.is_daemon_healthy():
        await iroh.ensure_daemon()
    return bool(iroh.is_active())


async def sync_idle_iroh_games(svc: Any) -> dict[str, int]:
    """Run one proactive P2P sync pass across all idle Iroh-managed games."""
    iroh = svc.iroh_client()
    if not await _ensure_iroh_ready(iroh):
        return {"pulled": 0, "pushed": 0}

    allow_pull = bool(svc.auto_sync_enabled("down"))
    allow_push = bool(svc.auto_sync_enabled("up"))
    pushed = await _retry_pending_pushes(svc)
    remote_index = await fetch_remote_save_index(iroh)

    pulled = 0
    for store, game_id in await _collect_idle_candidates():
        if _is_busy(svc, store, game_id) or not svc.iroh_active_for(store, game_id):
            continue
        p_down, p_up = await _sync_one_idle_game(
            svc,
            store,
            game_id,
            remote_index.get((store, game_id)),
            allow_pull=allow_pull,
            allow_seed_push=allow_push,
        )
        pulled += p_down
        pushed += p_up

    if pulled or pushed:
        logger.info("[IrohBgSync] idle pass synced pulled=%d pushed=%d", pulled, pushed)
    return {"pulled": pulled, "pushed": pushed}
