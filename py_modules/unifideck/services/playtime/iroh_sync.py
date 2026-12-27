"""services/playtime/iroh_sync.py — Cross-device playtime & recently-played sync via iroh.

Each paired device publishes ONLY its own local ``game_stats`` ledger to a
per-device key in the shared iroh document (``store="unifideck-playtime"``,
``game_id=<sanitized-device-id>``). Because devices never write to each
other's keys, pushes are conflict-free. Pulling reads every peer device's
snapshot discovered via ``/metrics`` and merges them into ``peer_playtime``:

- ``total_seconds`` = local + sum(peers)   (idempotent, no double-counting)
- ``last_played``   = max(local, peers)    (drives Steam Recently Played)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from unifideck.config.config_persistence import atomic_write_json
from unifideck.core.types import Events

from .db import newer_iso

if TYPE_CHECKING:
    from unifideck.event_bus.event_bus import EventBus
    from unifideck.services.cloud_save.iroh_client import IrohClient

    from .db import ActivityDatabase

logger = logging.getLogger(__name__)

PLAYTIME_IROH_STORE = "unifideck-playtime"
_LEDGER_FILENAME = "playtime.json"
_MAX_LEDGER_BYTES = 4 * 1024 * 1024
_SAFE_KEY_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def sanitize_device_key(device_id: str) -> str:
    """Convert a device ID into a stable URL-safe iroh ``game_id`` key."""
    cleaned = _SAFE_KEY_RE.sub("-", (device_id or "").strip()).strip(".-")
    if cleaned and len(cleaned) <= 64:
        return cleaned
    digest = hashlib.sha256((device_id or "unifideck").encode("utf-8")).hexdigest()[:16]
    return f"dev-{digest}"


def _canonical_digest(games: dict[str, dict[str, Any]]) -> str:
    encoded = json.dumps(games, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _clean_ledger_entry(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    store = str(entry.get("store") or "").strip()
    game_id = str(entry.get("game_id") or "").strip()
    if not store or not game_id:
        return None
    try:
        secs = max(0, int(entry.get("total_secs") or 0))
        sessions = max(0, int(entry.get("total_sessions") or 0))
    except (TypeError, ValueError):
        return None
    last_played = entry.get("last_played_at")
    last_str = str(last_played) if isinstance(last_played, str) and last_played else None
    if secs <= 0 and not last_str:
        return None
    return {
        "store": store,
        "game_id": game_id,
        "title": str(entry.get("title") or ""),
        "total_secs": secs,
        "total_sessions": sessions,
        "last_played_at": last_str,
    }


def _parse_ledger(path: Path) -> tuple[str, dict[str, dict[str, Any]]] | None:
    """Read and validate a pulled ``playtime.json`` snapshot."""
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > _MAX_LEDGER_BYTES:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    device_id = str(raw.get("device_id") or "").strip()
    games = raw.get("games")
    if not device_id or not isinstance(games, dict):
        return None
    clean: dict[str, dict[str, Any]] = {}
    for key, entry in games.items():
        cleaned = _clean_ledger_entry(entry)
        if cleaned is not None:
            clean[str(key)] = cleaned
    return device_id, clean


def merge_playtime_rows(
    local_rows: list[dict[str, Any]],
    peer_map: dict[tuple[str, str], dict[str, Any]],
    active_keys: set[str],
) -> list[dict[str, Any]]:
    """Combine local ``game_stats`` rows with aggregated ``peer_playtime``."""
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in local_rows:
        pair = (str(row["store"]), str(row["game_id"]))
        seen.add(pair)
        peer = peer_map.get(pair)
        if peer:
            out_row = dict(row)
            out_row["total_seconds"] = int(out_row["total_seconds"] or 0) + int(peer["total_secs"] or 0)
            out_row["session_count"] = int(out_row["session_count"] or 0) + int(peer["total_sessions"] or 0)
            out_row["last_played"] = newer_iso(out_row.get("last_played"), peer.get("last_played_at"))
            merged.append(out_row)
        else:
            merged.append(row)

    for (store, game_id), peer in peer_map.items():
        if (store, game_id) in seen:
            continue
        merged.append({
            "store": store,
            "game_id": game_id,
            "app_id": None,
            "title": peer["title"],
            "total_seconds": peer["total_secs"],
            "store_total_secs": None,
            "session_count": peer["total_sessions"],
            "last_played": peer["last_played_at"],
            "current_streak": 0,
            "longest_streak": 0,
            "is_active": f"{store}:{game_id}" in active_keys,
        })

    merged.sort(key=lambda r: int(r.get("total_seconds") or 0), reverse=True)
    return merged


class IrohPlaytimeSync:
    """Pushes local playtime ledger and pulls peer ledgers over iroh."""

    def __init__(
        self,
        db: ActivityDatabase,
        iroh_client: IrohClient,
        *,
        bus: EventBus | None = None,
        config: Any = None,
    ) -> None:
        self._db = db
        self._iroh = iroh_client
        self._bus = bus
        self._config = config
        self._lock = asyncio.Lock()
        self._last_pushed_digest: str = ""
        self._seen_peer_ts: dict[str, float] = {}

    def is_enabled(self) -> bool:
        """True when iroh is paired/active and playtime sync is allowed."""
        if self._config is not None:
            getter = getattr(self._config, "get_bool", None)
            if callable(getter) and not getter("cloud.iroh_playtime_sync", True):
                return False
        return bool(self._iroh.is_active())

    def _local_device_id(self) -> str:
        st = self._iroh.settings()
        return str(st.get("device_id") or "unifideck").strip() or "unifideck"

    def _db_closed(self) -> bool:
        return hasattr(self._db, "conn") and self._db.conn is None

    async def push_local(self, *, force: bool = False) -> bool:
        """Export and push this device's local playtime snapshot to iroh."""
        if not self.is_enabled() or self._db_closed():
            return False
        async with self._lock:
            if self._db_closed():
                return False
            games = self._db.export_local_playtimes()
            if not games:
                return False
            digest = _canonical_digest(games)
            if not force and digest == self._last_pushed_digest:
                return False
            device_id = self._local_device_id()
            key = sanitize_device_key(device_id)
            payload = {
                "version": 1,
                "device_id": device_id,
                "exported_at": int(time.time()),
                "games": games,
            }
            try:
                await self._push_payload(key, payload)
            except Exception as exc:
                logger.debug("[IrohPlaytimeSync] push failed: %s", exc)
                return False
            self._last_pushed_digest = digest
            logger.info(
                "[IrohPlaytimeSync] pushed %d local game(s) for device=%s",
                len(games), key,
            )
            return True

    async def _push_payload(self, key: str, payload: dict[str, Any]) -> None:
        with tempfile.TemporaryDirectory(prefix="unifideck-pt-push-") as tmp:
            ledger_path = Path(tmp) / _LEDGER_FILENAME
            await asyncio.to_thread(atomic_write_json, ledger_path, payload)
            await self._iroh.push_save(PLAYTIME_IROH_STORE, key, tmp)

    async def pull_peers(self) -> list[tuple[str, str]]:
        """Pull updated peer device playtime snapshots and merge into SQLite."""
        if not self.is_enabled() or self._db_closed():
            return []
        async with self._lock:
            local_key = sanitize_device_key(self._local_device_id())
            peers = await self._discover_updated_peers(local_key)
            if not peers:
                return []
            changed: list[tuple[str, str]] = []
            for peer_key, updated_at in peers:
                peer_changed = await self._pull_one_peer(peer_key, updated_at)
                changed.extend(peer_changed)
        if changed:
            logger.info(
                "[IrohPlaytimeSync] merged %d cross-device playtime update(s)",
                len(changed),
            )
            await self._notify_updated(changed)
        return changed

    def _peer_if_updated(
        self, entry: Any, local_key: str,
    ) -> tuple[str, float] | None:
        if not isinstance(entry, dict) or entry.get("store") != PLAYTIME_IROH_STORE:
            return None
        peer_key = str(entry.get("game_id") or "").strip()
        if not peer_key or peer_key == local_key:
            return None
        updated_at = float(entry.get("updated_at") or 0.0)
        if updated_at > 0.0 and self._seen_peer_ts.get(peer_key, -1.0) >= updated_at:
            return None
        return (peer_key, updated_at)

    async def _discover_updated_peers(self, local_key: str) -> list[tuple[str, float]]:
        try:
            metrics = await self._iroh.get_metrics()
        except Exception as exc:
            logger.debug("[IrohPlaytimeSync] metrics query failed: %s", exc)
            return []
        raw_games = metrics.get("games") if isinstance(metrics, dict) else None
        if not isinstance(raw_games, list):
            return []
        return [
            peer
            for entry in raw_games
            if (peer := self._peer_if_updated(entry, local_key)) is not None
        ]

    async def _pull_one_peer(
        self, peer_key: str, updated_at: float,
    ) -> list[tuple[str, str]]:
        try:
            with tempfile.TemporaryDirectory(prefix="unifideck-pt-pull-") as tmp:
                await self._iroh.pull_save(PLAYTIME_IROH_STORE, peer_key, tmp)
                parsed = await asyncio.to_thread(_parse_ledger, Path(tmp) / _LEDGER_FILENAME)
        except Exception as exc:
            logger.debug("[IrohPlaytimeSync] pull failed for peer=%s: %s", peer_key, exc)
            return []
        if parsed is None:
            return []
        device_id, games = parsed
        changed = self._db.upsert_peer_playtimes(device_id, games)
        if updated_at > 0.0:
            self._seen_peer_ts[peer_key] = updated_at
        return changed

    async def _notify_updated(self, changed: list[tuple[str, str]]) -> None:
        if self._bus is None or not changed:
            return
        for store, game_id in changed:
            await self._bus.emit(
                Events.PLAYTIME_UPDATED,
                store=store,
                game_id=game_id,
                duration_secs=0,
            )

    async def sync_once(self) -> dict[str, Any]:
        """Push local changes and pull peer snapshots."""
        pushed = await self.push_local()
        changed = await self.pull_peers()
        return {"pushed": pushed, "updated_count": len(changed)}
