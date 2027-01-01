"""Unit tests for baseline vs. incremental New-to-Library recency stamping."""

from __future__ import annotations

from typing import Any

from unifideck.core.types import Game
from unifideck.event_bus.event_bus import EventBus
from unifideck.services.metadata_service import MetadataService
from unifideck.services.metadata_steam_mixin import (
    SHORTCUT_ADDED_NS,
    SHORTCUT_ADDED_SCHEMA,
    SHORTCUT_ADDED_SCHEMA_KEY,
)


class _MemStore:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = dict(initial or {})


class _MemCache:
    def __init__(self, stores: dict[str, dict[str, Any]] | None = None) -> None:
        self._stores: dict[str, _MemStore] = {
            k: _MemStore(v) for k, v in (stores or {}).items()
        }

    def _ns(self, namespace: str) -> dict[str, Any]:
        if namespace not in self._stores:
            self._stores[namespace] = _MemStore()
        return self._stores[namespace]._data

    def get(self, namespace: str, key: str) -> Any:
        return self._ns(namespace).get(key)

    def set(self, namespace: str, key: str, value: Any, *, flush: bool = True) -> None:
        del flush
        self._ns(namespace)[key] = value

    def clear(self, namespace: str) -> None:
        self._ns(namespace).clear()

    def flush(self, namespace: str) -> None:
        del namespace


def _game(store: str, gid: str, app_id: int) -> Game:
    return Game(app_id=app_id, store=store, store_game_id=gid, title=f"{store}-{gid}")


def test_large_initial_store_is_baselined_and_future_additions_are_stamped() -> None:
    cache = _MemCache()
    svc = MetadataService(EventBus(), cache)  # type: ignore[arg-type]

    backlog = [_game("epic", f"g{i}", 1000 + i) for i in range(25)]
    stamped_initial = svc.record_sync_recency(backlog, now=1_700_000_000)
    assert stamped_initial == 0
    assert all(cache.get(SHORTCUT_ADDED_NS, str(g.app_id)) == 0 for g in backlog)

    # Next sync adds one new game: only that game gets stamped as New to Library.
    new_game = _game("epic", "new-buy", 9999)
    stamped_next = svc.record_sync_recency([*backlog, new_game], now=1_700_001_234)
    assert stamped_next == 1
    assert cache.get(SHORTCUT_ADDED_NS, "9999") == 1_700_001_234
    assert cache.get(SHORTCUT_ADDED_NS, "1000") == 0


def test_small_new_store_stamps_initial_games_immediately() -> None:
    cache = _MemCache()
    svc = MetadataService(EventBus(), cache)  # type: ignore[arg-type]

    selfhosted_games = [_game("selfhosted", f"rance-{i}", 2000 + i) for i in range(9)]
    stamped = svc.record_sync_recency(selfhosted_games, now=1_700_005_000)
    assert stamped == 9
    assert all(
        cache.get(SHORTCUT_ADDED_NS, str(g.app_id)) == 1_700_005_000
        for g in selfhosted_games
    )


def test_v1_migration_clears_legacy_backlog_and_only_stamps_new_additions() -> None:
    cache = _MemCache(
        {
            "metadata": {"dlsite:RJ111": {"title": "Old Game"}},
            SHORTCUT_ADDED_NS: {"3001": 1_699_000_000},
        }
    )
    svc = MetadataService(EventBus(), cache)  # type: ignore[arg-type]

    # Legacy v1 stamp was cleared on boot so upgrading does not flood Recent Games.
    assert cache.get(SHORTCUT_ADDED_NS, SHORTCUT_ADDED_SCHEMA_KEY) == SHORTCUT_ADDED_SCHEMA
    assert cache.get(SHORTCUT_ADDED_NS, "3001") is None

    # First post-upgrade sync baselines existing dlsite store as 0.
    old_game = _game("dlsite", "RJ111", 3001)
    assert svc.record_sync_recency([old_game], now=1_700_010_000) == 0
    assert cache.get(SHORTCUT_ADDED_NS, "3001") == 0

    # Subsequent purchase on dlsite gets stamped immediately (even with no Steam match).
    bought = _game("dlsite", "RJ999", 3002)
    assert svc.record_sync_recency([old_game, bought], now=1_700_020_000) == 1
    assert cache.get(SHORTCUT_ADDED_NS, "3002") == 1_700_020_000


def test_migrated_store_stamps_only_actual_additions_even_in_large_batches() -> None:
    cache = _MemCache({"metadata": {"dlsite:old": {"title": "Old"}}})
    svc = MetadataService(EventBus(), cache)  # type: ignore[arg-type]
    updated = _game("dlsite", "old", -42)
    bought = [_game("dlsite", f"new{i}", -100 - i) for i in range(22)]
    games = [updated, *bought]
    additions = {"dlsite": [g.store_game_id for g in bought]}
    assert svc.record_sync_recency(games, now=1234, additions=additions) == 22
    assert cache.get(SHORTCUT_ADDED_NS, "-42") == 0
    assert svc.record_sync_recency(games, now=5678, additions={"dlsite": []}) == 0
    assert all(cache.get(SHORTCUT_ADDED_NS, str(g.app_id)) == 1234 for g in bought)


async def test_sync_exposes_only_new_shortcuts_to_steam(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from unifideck.rpc.mixins._library_facets import build_enrichment_map

    cache = _MemCache({"metadata": {"dlsite:old": {}}})
    svc = MetadataService(EventBus(), cache)  # type: ignore[arg-type]
    enrich = AsyncMock()
    monkeypatch.setattr(svc, "_run_enrichment", enrich)
    old, new = _game("dlsite", "old", -42), _game("dlsite", "new", -43)
    await svc._on_sync_complete(
        games=[old, new, _game("gog", "other", -44)],
        fetched_stores=["dlsite"], changed_game_ids={"dlsite": ["new"]},
        added_game_ids={"dlsite": ["new"]},
    )
    assert svc._enrichment_task is not None
    await svc._enrichment_task
    enrich.assert_awaited_once_with([new], is_force=False, skip=False)
    assert cache.get(SHORTCUT_ADDED_NS, "-44") is None
    assert cache.get(SHORTCUT_ADDED_NS, "-42") == 0
    facets = build_enrichment_map(cache, [old, new])
    assert facets[str(-43 & 0xFFFFFFFF)]["date_added_unix"] > 0
    assert facets[str(-42 & 0xFFFFFFFF)]["date_added_unix"] == 0
