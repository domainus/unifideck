"""Unit tests for cross-device playtime & recently-played sync over iroh."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from unifideck.core.types import Events
from unifideck.event_bus.event_bus import EventBus
from unifideck.services.playtime.db import ActivityDatabase
from unifideck.services.playtime.iroh_sync import (
    PLAYTIME_IROH_STORE,
    IrohPlaytimeSync,
    sanitize_device_key,
)
from unifideck.services.playtime.service import PlaytimeService
from unifideck.services.shortcut.persistence import read_vdf, write_vdf
from unifideck.services.shortcut.reconcile_helpers import (
    _load_playtime_last_played,
    sync_last_play_times_to_vdf,
)


class _FakeIroh:
    """In-memory stand-in for IrohClient supporting per-device push/pull/metrics."""

    def __init__(self, device_id: str, *, active: bool = True) -> None:
        self._device_id = device_id
        self._active = active
        self.blobs: dict[tuple[str, str], dict[str, bytes]] = {}
        self.updated_at: dict[tuple[str, str], float] = {}
        self.push_calls: int = 0
        self.pull_calls: int = 0
        self._clock: float = 100.0

    def is_active(self) -> bool:
        return self._active

    def settings(self) -> dict[str, Any]:
        return {"device_id": self._device_id, "enabled": self._active, "paired": self._active}

    async def push_save(self, store: str, game_id: str, local_dir: str) -> dict[str, Any]:
        self.push_calls += 1
        self._clock += 1.0
        def _read_all() -> dict[str, bytes]:
            return {
                p.name: p.read_bytes()
                for p in Path(local_dir).iterdir()
                if p.is_file()
            }
        self.blobs[(store, game_id)] = await asyncio.to_thread(_read_all)
        self.updated_at[(store, game_id)] = self._clock
        return {"ok": True}

    async def pull_save(self, store: str, game_id: str, local_dir: str) -> dict[str, Any]:
        self.pull_calls += 1
        files = self.blobs.get((store, game_id), {})
        def _write_all() -> None:
            for name, content in files.items():
                (Path(local_dir) / name).write_bytes(content)
        await asyncio.to_thread(_write_all)
        return {"ok": True, "extracted_files": len(files)}

    async def get_metrics(self) -> dict[str, Any]:
        return {
            "ok": True,
            "games": [
                {
                    "store": store,
                    "game_id": game_id,
                    "device_id": game_id,
                    "updated_at": self.updated_at[(store, game_id)],
                }
                for (store, game_id) in self.blobs
            ],
        }


def _seed_local_game(
    db: ActivityDatabase,
    *,
    store: str,
    game_id: str,
    title: str,
    app_id: int,
    total_secs: int,
    last_played_at: str,
    sessions: int = 1,
) -> None:
    gid = db.get_or_create_game(store, game_id, title, app_id)
    db.execute(
        """INSERT INTO game_stats
           (game_id, total_secs, total_sessions, avg_session_secs,
            max_session_secs, first_played_at, last_played_at,
            current_streak_days, longest_streak_days)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1)""",
        (gid, total_secs, sessions, total_secs, total_secs, last_played_at, last_played_at),
    )
    db._require_conn().commit()


def test_sanitize_device_key_handles_special_chars() -> None:
    assert sanitize_device_key("bazzite-fremont") == "bazzite-fremont"
    assert sanitize_device_key("Ryan's Steam Deck!") == "Ryan-s-Steam-Deck"
    assert sanitize_device_key("x" * 100).startswith("dev-")


@pytest.mark.asyncio
async def test_two_device_push_pull_is_idempotent_and_merges_peer_only_games(
    tmp_path: Path,
) -> None:
    shared_blobs: dict[tuple[str, str], dict[str, bytes]] = {}
    shared_ts: dict[tuple[str, str], float] = {}

    # Device A: Steam Machine (played DLsite RJ259845 + shared GOG game)
    iroh_a = _FakeIroh("steam-machine")
    iroh_a.blobs = shared_blobs
    iroh_a.updated_at = shared_ts
    db_a = ActivityDatabase(str(tmp_path / "machine.db"))
    assert db_a.open() == 3
    _seed_local_game(
        db_a,
        store="dlsite", game_id="RJ259845", title="Red Hood's Woods",
        app_id=2147483650, total_secs=3600,
        last_played_at="2026-12-26T10:00:00.000000Z", sessions=2,
    )
    _seed_local_game(
        db_a,
        store="gog", game_id="123", title="Shared RPG",
        app_id=2147483651, total_secs=1800,
        last_played_at="2026-12-26T11:00:00.000000Z", sessions=1,
    )
    sync_a = IrohPlaytimeSync(db_a, iroh_a)  # type: ignore[arg-type]
    assert await sync_a.push_local() is True
    # Second push with no local changes is a no-op.
    assert await sync_a.push_local() is False
    assert iroh_a.push_calls == 1

    # Device B: Steam Deck (never played DLsite RJ259845 locally, played Shared RPG earlier)
    iroh_b = _FakeIroh("steam-deck")
    iroh_b.blobs = shared_blobs
    iroh_b.updated_at = shared_ts
    bus_b = EventBus()
    emitted: list[dict[str, Any]] = []
    bus_b.on(Events.PLAYTIME_UPDATED, lambda **kw: emitted.append(kw))

    svc_b = PlaytimeService(bus_b, str(tmp_path / "deck.db"), iroh_client=iroh_b)
    await svc_b.start()
    assert svc_b._db is not None
    _seed_local_game(
        svc_b._db,
        store="gog", game_id="123", title="Shared RPG",
        app_id=2147483651, total_secs=600,
        last_played_at="2026-12-25T09:00:00.000000Z", sessions=1,
    )
    # Wait for initial background sync task to settle, then pull explicitly.
    await asyncio.sleep(0.05)
    assert svc_b._iroh_sync is not None
    await svc_b._iroh_sync.sync_once()

    # DLsite game played ONLY on Steam Machine appears on Steam Deck!
    dlsite_pt = await svc_b.get_playtime("dlsite", "RJ259845")
    assert dlsite_pt["total_seconds"] == 3600
    assert dlsite_pt["session_count"] == 2
    assert dlsite_pt["last_played"] == "2026-12-26T10:00:00.000000Z"

    # Shared GOG game sums local + peer seconds and takes newer last_played!
    gog_pt = await svc_b.get_playtime("gog", "123")
    assert gog_pt["total_seconds"] == 2400
    assert gog_pt["session_count"] == 2
    assert gog_pt["last_played"] == "2026-12-26T11:00:00.000000Z"

    # get_all_playtimes includes both games with merged totals.
    all_rows = {f"{r['store']}:{r['game_id']}": r for r in await svc_b.get_all_playtimes()}
    assert set(all_rows) == {"dlsite:RJ259845", "gog:123"}
    assert all_rows["dlsite:RJ259845"]["app_id"] is None
    assert all_rows["dlsite:RJ259845"]["total_seconds"] == 3600
    assert all_rows["gog:123"]["total_seconds"] == 2400

    # Exporting Device B's local ledger MUST NOT re-export Device A's peer rows!
    exported_b = svc_b._db.export_local_playtimes()
    assert set(exported_b) == {"gog:123"}
    assert exported_b["gog:123"]["total_secs"] == 600

    # Re-pulling does not double count or re-emit.
    before_emits = len(emitted)
    assert await svc_b._iroh_sync.pull_peers() == []
    assert len(emitted) == before_emits
    assert (await svc_b.get_playtime("gog", "123"))["total_seconds"] == 2400

    await svc_b.stop()
    db_a.close()


@pytest.mark.asyncio
async def test_iroh_playtime_sync_noops_when_disabled(tmp_path: Path) -> None:
    db = ActivityDatabase(str(tmp_path / "pt.db"))
    db.open()
    _seed_local_game(
        db, store="dlsite", game_id="RJ1", title="T",
        app_id=1, total_secs=60, last_played_at="2026-12-26T00:00:00Z",
    )
    inactive = _FakeIroh("deck", active=False)
    sync = IrohPlaytimeSync(db, inactive)  # type: ignore[arg-type]
    assert await sync.push_local() is False
    assert await sync.pull_peers() == []

    # Active iroh but config toggle disabled
    cfg = MagicMock()
    cfg.get_bool.return_value = False
    active = _FakeIroh("deck", active=True)
    sync_off = IrohPlaytimeSync(db, active, config=cfg)  # type: ignore[arg-type]
    assert await sync_off.push_local() is False
    assert await sync_off.pull_peers() == []
    db.close()


@pytest.mark.asyncio
async def test_sync_last_play_times_to_vdf_advances_monotonically_from_peer_playtime(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = ActivityDatabase(str(data_dir / "playtime.db"))
    db.open()
    db.upsert_peer_playtimes(
        "steam-machine",
        {
            "dlsite:RJ259845": {
                "store": "dlsite",
                "game_id": "RJ259845",
                "title": "Red Hood's Woods",
                "total_secs": 900,
                "total_sessions": 1,
                "last_played_at": "2026-12-26T12:00:00.000000Z",
            },
        },
    )
    db.close()

    by_key, _ = _load_playtime_last_played(str(data_dir))
    assert "dlsite:RJ259845" in by_key
    expected_ts = by_key["dlsite:RJ259845"]
    assert expected_ts > 0

    launcher = "/usr/local/bin/unifideck-launcher"
    vdf_path = tmp_path / "shortcuts.vdf"
    await write_vdf(
        str(vdf_path),
        {
            "shortcuts": {
                "0": {
                    "appid": -100,
                    "AppName": "Red Hood's Woods",
                    "Exe": f'"{launcher}"',
                    "LaunchOptions": "dlsite:RJ259845",
                    "LastPlayTime": 0,
                },
                "1": {
                    "appid": -101,
                    "AppName": "Foreign Non-Steam App",
                    "Exe": '"/usr/bin/other"',
                    "LaunchOptions": "",
                    "LastPlayTime": 123,
                },
            },
        },
        str(data_dir),
    )

    updated = await sync_last_play_times_to_vdf(str(vdf_path), str(data_dir), launcher)
    assert updated == 1

    loaded = await read_vdf(str(vdf_path))
    assert loaded["shortcuts"]["0"]["LastPlayTime"] == expected_ts
    assert loaded["shortcuts"]["1"]["LastPlayTime"] == 123

    # Running again when already up-to-date is a no-op (0 writes).
    assert await sync_last_play_times_to_vdf(str(vdf_path), str(data_dir), launcher) == 0
    assert PLAYTIME_IROH_STORE == "unifideck-playtime"
