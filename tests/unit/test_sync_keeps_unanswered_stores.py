"""A store that gives no answer keeps only its installed games (sync_finalize_mixin).

A sync used to replace the whole in-memory library with the stores it
fetched, and save that to ``library_cache.json``. A store that was briefly
unavailable (Xbox PC switched off and on while a sync started) lost its
installed games too, so they dropped out of Installed until the next good
sync. Such a store now keeps its installed games and nothing else: a
signed-out store does not keep its library on show.
"""
from __future__ import annotations

from types import SimpleNamespace

from unifideck.core import sync_finalize_mixin as m
from unifideck.core.types import Game


class _Svc(m._SyncFinalizeMixin):
    def __init__(self, stores: list[str], previous: dict[str, list[Game]]) -> None:
        self._registry = SimpleNamespace(all=lambda: [SimpleNamespace(store_name=s) for s in stores])
        self._all_games = previous


def _game(store: str, gid: str, installed: bool = False) -> Game:
    return Game(app_id=0, store=store, store_game_id=gid, title=gid, installed=installed)


def test_unfetched_store_keeps_only_its_installed_games() -> None:
    installed = _game("microsoft", "9P20JCF7BV93", installed=True)
    svc = _Svc(
        ["epic", "microsoft"],
        {"epic": [_game("epic", "old")], "microsoft": [installed, _game("microsoft", "owned")]},
    )
    fresh = {"epic": [_game("epic", "new")]}
    result = svc._with_unanswered_stores(fresh, {})
    assert result["epic"] == fresh["epic"]
    assert result["microsoft"] == [installed]


def test_unfetched_store_with_nothing_installed_is_dropped() -> None:
    svc = _Svc(["microsoft"], {"microsoft": [_game("microsoft", "owned")]})
    assert "microsoft" not in svc._with_unanswered_stores({}, {})


def test_failed_store_with_nothing_keeps_its_cached_library() -> None:
    installed = _game("gog", "a", installed=True)
    uninstalled = _game("gog", "b", installed=False)
    svc = _Svc(["gog"], {"gog": [installed, uninstalled]})
    assert svc._with_unanswered_stores({"gog": []}, {"gog": "timeout"})["gog"] == [
        installed,
        uninstalled,
    ]


def test_a_store_that_answered_is_taken_at_its_word() -> None:
    svc = _Svc(
        ["gog", "epic"],
        {"gog": [_game("gog", "a", installed=True)], "epic": [_game("epic", "b", installed=True)]},
    )
    partial = [_game("epic", "c")]
    result = svc._with_unanswered_stores({"gog": [], "epic": partial}, {"epic": "page 3 failed"})
    assert result["gog"] == [], "an empty answer without an error is authoritative"
    assert result["epic"] is partial, "a partial answer replaces the old one"


def test_stores_no_longer_registered_are_dropped() -> None:
    svc = _Svc(["epic"], {"epic": [], "removed": [_game("removed", "x", installed=True)]})
    assert "removed" not in svc._with_unanswered_stores({"epic": []}, {})


async def test_epic_reader_returns_none_when_legendary_fails() -> None:
    from unittest.mock import AsyncMock

    from unifideck.stores.epic.library import EpicLibraryReader

    reader = EpicLibraryReader(cli_path="/bin/legendary")
    reader._run_legendary_json = AsyncMock(return_value=None)  # type: ignore[method-assign]
    assert await reader.read_owned_games() is None

    reader._run_legendary_json = AsyncMock(return_value=[])  # type: ignore[method-assign]
    assert await reader.read_owned_games() == []


async def test_resume_interrupted_sync_waits_for_network(
    tmp_path: object, monkeypatch: object,
) -> None:
    import asyncio
    from pathlib import Path
    from unittest.mock import AsyncMock

    import unifideck.core.sync_service as sync_mod
    from unifideck.core.sync_changes import SyncChanges
    from unifideck.core.sync_queue import sync_plan
    from unifideck.core.sync_service import SyncService
    from unifideck.event_bus import EventBus
    from unifideck.stores import StoreRegistry

    bus = EventBus()
    reg = StoreRegistry(bus)
    svc = SyncService(reg, bus)
    changes = SyncChanges(Path(str(tmp_path)) / "checkpoint.json")
    changes.begin(sync_plan(source="manual").resolve(["epic", "gog"]))
    svc._changes = changes

    checks = iter([False, False, True])
    monkeypatch.setattr(  # type: ignore[attr-defined]
        SyncService, "_network_reachable",
        staticmethod(AsyncMock(side_effect=lambda: next(checks, True))),
    )
    monkeypatch.setattr(sync_mod, "_RESUME_POLL_INTERVAL_SECONDS", 0.01)  # type: ignore[attr-defined]
    monkeypatch.setattr(sync_mod, "_RESUME_MAX_WAIT_SECONDS", 1.0)  # type: ignore[attr-defined]
    enqueued: list[object] = []
    svc.enqueue = AsyncMock(side_effect=enqueued.append)  # type: ignore[method-assign]

    await svc.resume_interrupted_sync()
    assert enqueued == [], "must not enqueue immediately while offline"
    assert svc._resume_wait_task is not None
    await asyncio.wait_for(svc._resume_wait_task, timeout=1.0)
    assert len(enqueued) == 1
    await svc.stop_worker()
