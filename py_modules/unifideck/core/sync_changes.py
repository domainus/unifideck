"""Library deltas and an atomic checkpoint for interrupted syncs."""
from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any

from unifideck.config.config_persistence import atomic_write_json, load_json_layer

from .sync_queue import SyncPlan

if TYPE_CHECKING:
    from pathlib import Path

    from .sync_queue import ResolvedRun
    from .types import Game

logger = logging.getLogger(__name__)


def revision(game: Game) -> tuple[Any, ...]:
    """Store-provided revision plus fields that affect lookup and artwork."""
    meta = game.metadata
    return (
        game.title, game.icon_url, game.hero_url, game.logo_url,
        meta.get("revision"), meta.get("version"), meta.get("build_id"),
        meta.get("updated_at"), meta.get("translation_id"), meta.get("cover_url"),
    )


def _index(games: list[Game]) -> dict[str, tuple[Any, ...]]:
    return {game.store_game_id: revision(game) for game in games}


class SyncChanges:
    """Match completed enrichment to the library's existing per-store timestamps.

    A cache saved at fetch time is not evidence that artwork finished. Only
    commit the matching timestamp once the entire phase chain has drained.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        data = load_json_layer(path)
        stamps = data.get("completed")
        self.completed: dict[str, float] = stamps if isinstance(stamps, dict) else {}
        self.active = {key: data.get(key) for key in ("fetch", "artwork")}
        self.pending: set[str] = set()

    def _save(self) -> None:
        try:
            atomic_write_json(self.path, {"completed": self.completed, **self.active})
        except OSError as exc:
            logger.warning("[SyncService] cannot save sync checkpoint: %s", exc)

    def resume_plan(self) -> SyncPlan:
        """Recheck availability, reuse store caches and never overwrite custom art."""
        fetch = self.active.get("fetch")
        art = self.active.get("artwork")
        if not isinstance(fetch, list) or not isinstance(art, list):
            return SyncPlan()
        if not all(isinstance(name, str) for name in [*fetch, *art]):
            return SyncPlan()
        return SyncPlan.for_stores(fetch, fetch="cached", source="resume").merge(
            SyncPlan.for_stores(art, art="missing", source="resume"),
        )

    def begin(self, run: ResolvedRun) -> None:
        self.active = {"fetch": sorted(run.fetched), "artwork": sorted(run.artwork_stores)}
        self.pending.clear()
        self._save()

    def compare(
        self, before: dict[str, list[Game]], after: dict[str, list[Game]],
        run: ResolvedRun, errors: dict[str, str], stamps: dict[str, float],
    ) -> tuple[dict[str, int], dict[str, list[str]], dict[str, list[str]]]:
        """Keep shortcut reconciliation whole. Narrow only enrichment work."""
        summary = {"added": 0, "updated": 0, "removed": 0, "failed_stores": len(errors)}
        changed: dict[str, list[str]] = {}
        additions: dict[str, list[str]] = {}
        for store in (run.fetched & after.keys()) - errors.keys():
            old = _index(before.get(store, []))
            new = _index(after[store])
            added = new.keys() - old.keys()
            # A prior library distinguishes purchases from edits even when
            # a force refresh or an unfinished artwork run disables filtering.
            if store in before and (old or store in stamps):
                additions[store] = sorted(added)
            updated = {key for key in new.keys() & old.keys() if new[key] != old[key]}
            summary["added"] += len(added)
            summary["updated"] += len(updated)
            summary["removed"] += len(old.keys() - new.keys())
            if store in run.artwork_stores:
                self.pending.add(store)
            if run.is_force or store in run.art_replace:
                continue
            if store in stamps and self.completed.get(store) == stamps[store]:
                changed[store] = sorted(added | updated)
        return summary, changed, additions

    def finish(self, stamps: dict[str, float] | None = None) -> None:
        if stamps is not None:
            self.completed.update({s: stamps[s] for s in self.pending if s in stamps})
        self.pending.clear()
        self.active.clear()
        self._save()

    def reset(self) -> None:
        self.completed.clear()
        self.pending.clear()
        self.active.clear()
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)
