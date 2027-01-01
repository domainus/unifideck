"""Regression coverage for the restart checkpoint and per-store changes."""
from __future__ import annotations

from unifideck.core.sync_changes import SyncChanges
from unifideck.core.sync_queue import SyncPlan, sync_plan
from unifideck.core.types import Game


def test_resume_only_requested_stores_without_redownloading_custom_images(tmp_path):
    path = tmp_path / "checkpoint.json"
    sync = SyncChanges(path)
    plan = sync_plan(stores=["gog"], force=True, resync_artwork=True).merge(
        SyncPlan.for_stores(["epic"], art="missing"),
    )
    sync.begin(plan.resolve(["gog", "epic"]))
    recovered = SyncChanges(path).resume_plan().resolve(["epic", "gog", "amazon"])
    assert recovered.fetch_cached == {"gog"}
    assert recovered.art_missing == {"epic", "gog"}
    assert not recovered.art_replace and not recovered.fetch_force
    sync.finish()
    assert SyncChanges(path).resume_plan().is_empty


def test_summary_ignores_unanswered_store_and_respects_completed_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    run = sync_plan().resolve(["epic", "gog"])
    old = {
        "epic": [Game(1, "epic", "a", "First"), Game(2, "epic", "b", "Second")],
        "gog": [Game(3, "gog", "g", "GOG")],
    }
    sync = SyncChanges(path)
    sync.begin(run)
    assert sync.compare({}, old, run, {}, {})[2] == {}
    stamps = {"epic": 5.0, "gog": 7.0}
    sync.finish(stamps)
    new = {
        "epic": [Game(2, "epic", "b", "Second"), Game(4, "epic", "c", "New")],
        "gog": [],
    }
    sync = SyncChanges(path)
    summary, changed, additions = sync.compare(old, new, run, {"gog": "offline"}, stamps)
    assert summary == {"added": 1, "updated": 0, "removed": 1, "failed_stores": 1}
    assert changed == {"epic": ["c"]}
    assert additions == {"epic": ["c"]}
    _, retry, retry_additions = sync.compare(old, new, run, {"gog": "offline"}, {"epic": 6.0})
    assert "epic" not in retry
    assert retry_additions == additions
