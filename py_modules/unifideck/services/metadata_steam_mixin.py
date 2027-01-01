"""services/metadata_steam_mixin.py — Steam-side metadata tail for MetadataService.

Extracted from ``metadata_service.py`` to keep that file under the
550-LOC volumetry cap. Owns the Steam-Store tail of per-game
enrichment: shortcut → real-AppID resolution, the rich ``appdetails``
payload, the review summary, and the Date-Added stamp. All consumed
state (``_cache``, ``_config``) is declared as ``TYPE_CHECKING``
annotations — the host MetadataService provides it at runtime.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import aiohttp

    from unifideck.config import ConfigManager
    from unifideck.core.cache_manager import CacheManager
    from unifideck.core.types import Game

logger = logging.getLogger(__name__)

# Two caches for the Steam Store patcher (SteamStorePatcher.ts).
# ``STEAM_REAL_APPID_NS`` maps each Unifideck shortcut's synthetic
# AppID to the real Steam Store AppID found by ``search_store``.
# ``STEAM_METADATA_NS`` holds the rich ``appdetails`` payload per
# real Steam AppID. The frontend reads both via dedicated RPCs.
#: The merged per-game metadata payload written by ``MetadataService``
#: and topped up by ``metadata_backfill``. Declared here with the other
#: namespace constants so the three readers share one spelling.
CACHE_NAMESPACE = "metadata"
STEAM_REAL_APPID_NS = "steam_real_appid"
#: Title each MISS above was searched under — see ``steam_appid_miss_stale``.
STEAM_APPID_MISS_NS = "steam_appid_miss"
STEAM_METADATA_NS = "steam_metadata"
STEAM_REVIEWS_NS = "steam_reviews"
SHORTCUT_ADDED_NS = "shortcut_added"
SHORTCUT_ADDED_SCHEMA_KEY = "_schema_v"
SHORTCUT_ADDED_SCHEMA = 2
BASELINE_STORES_KEY = "_baseline_stores"
MIGRATED_STORES_KEY = "_migrated_stores"
INITIAL_STORE_NEW_CAP = 15


def _existing_metadata_stores(cache: Any) -> list[str]:
    """Return sorted store names already present in the ``metadata`` cache."""
    stores = getattr(cache, "_stores", None)
    if not isinstance(stores, dict):
        return []
    raw = getattr(stores.get(CACHE_NAMESPACE), "_data", None)
    if not isinstance(raw, dict):
        return []
    found: set[str] = set()
    for key in raw:
        if isinstance(key, str) and ":" in key:
            store = key.split(":", 1)[0].strip()
            if store and store != "steam":
                found.add(store)
    return sorted(found)


def _group_nonsteam_by_store(games: list[Game]) -> dict[str, list[Game]]:
    by_store: dict[str, list[Game]] = {}
    for g in games:
        if g.store == "steam" or not g.app_id:
            continue
        by_store.setdefault(g.store, []).append(g)
    return by_store


def steam_appid_miss_stale(
    cache: CacheManager, app_id: int, title: str,
) -> bool:
    """Whether a cached "no Steam counterpart" verdict predates the title.

    ``_resolve_steam_id`` finds the real Steam AppID with
    ``library.search_store(game.title)`` — the title is the whole query. A
    negative result was therefore only ever a statement about *that* title,
    but it was cached under the shortcut AppID with nothing recording which
    title it referred to, so it outlived the answer.

    That is not hypothetical. A GameVault game arrived from the user's own
    server as ``Test Game 2026``, which of course matched nothing on Steam;
    once they curated it into ``Ghost of Tsushima`` the ``-1`` still stood,
    and everything hanging off a real Steam AppID stayed empty — the
    ProtonDB / Deck-Verified tier read "UNKNOWN" for a game with thousands
    of ProtonDB reports. Positive mappings are deliberately NOT invalidated
    here: ``_resolve_steam_id``'s docstring explains why a good match must
    survive a flaky search, and a rename rarely invalidates one.

    A miss recorded before this cache existed has no title. Treat it as
    stale: one re-search per affected game, once, then it is recorded
    properly.
    """
    try:
        searched = cache.get(STEAM_APPID_MISS_NS, str(app_id))
    except Exception:
        return True
    return searched != title


class _SteamMetadataMixin:
    """Steam appdetails/reviews resolution composed into MetadataService."""

    # State provided by the host MetadataService at runtime.
    _cache: CacheManager
    _config: ConfigManager | None

    async def fetch_appdetails_for_game(
        self,
        game: Game,
        *,
        hint_steam_id: int | None = None,
        session: aiohttp.ClientSession | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Resolve a game to a real Steam AppID, fetch its rich appdetails.

        ``force=True`` (force sync) re-resolves the AppID mapping and
        re-fetches appdetails + reviews, overwriting cached entries.
        """
        from unifideck.steam.appdetails import fetch_appdetails
        steam_id = await self._resolve_steam_id(
            game, hint_steam_id, session=session, force=force,
        )
        if steam_id is None:
            self._cache_set_safely(
                STEAM_REAL_APPID_NS, str(game.app_id), -1,
            )
            # Record WHAT missed. ``search_store`` matches on the title, so a
            # later title makes this miss inapplicable rather than settled.
            self._cache_set_safely(
                STEAM_APPID_MISS_NS, str(game.app_id), game.title,
            )
            return None
        self._cache_set_safely(
            STEAM_REAL_APPID_NS, str(game.app_id), steam_id,
        )
        if not force:
            try:
                existing = self._cache.get(STEAM_METADATA_NS, str(steam_id))
                if isinstance(existing, dict):
                    return cast("dict[str, Any]", existing)
            except Exception:
                logger.debug(
                    "[MetadataService] metadata cache read failed", exc_info=True,
                )
        data = await fetch_appdetails(steam_id, config=self._config, session=session)
        if data is None:
            return None
        self._cache_set_safely(STEAM_METADATA_NS, str(steam_id), data)
        await self._fetch_reviews(steam_id, session=session, force=force)
        return data

    async def _fetch_reviews(
        self,
        steam_id: int,
        session: aiohttp.ClientSession | None = None,
        *,
        force: bool = False,
    ) -> None:
        """Fetch + cache the Steam review summary for ``steam_id`` once."""
        if not force:
            try:
                if self._cache.get(STEAM_REVIEWS_NS, str(steam_id)) is not None:
                    return
            except Exception:
                logger.debug(
                    "[MetadataService] reviews cache read failed", exc_info=True,
                )
        from unifideck.steam.appreviews import fetch_appreviews
        reviews = await fetch_appreviews(
            steam_id, config=self._config, session=session,
        )
        if reviews is not None:
            self._cache_set_safely(STEAM_REVIEWS_NS, str(steam_id), reviews)

    def _ensure_recency_schema(self) -> None:
        """One-time v1 → v2 migration for ``shortcut_added``.

        Legacy builds stamped ``now`` into ``shortcut_added`` for every
        Steam-matched game on first sync, which flooded Steam's Home
        "Recent Games" shelf when projected into ``rt_purchased_time``.
        Clearing legacy v1 entries and recording already-known stores in
        ``_migrated_stores`` prevents old backlogs from flashing on upgrade
        while letting genuinely new games appear as "New to Library".
        """
        try:
            if self._cache.get(SHORTCUT_ADDED_NS, SHORTCUT_ADDED_SCHEMA_KEY) == SHORTCUT_ADDED_SCHEMA:
                return
            migrated = _existing_metadata_stores(self._cache)
            if hasattr(self._cache, "clear"):
                self._cache.clear(SHORTCUT_ADDED_NS)
            self._cache.set(
                SHORTCUT_ADDED_NS, SHORTCUT_ADDED_SCHEMA_KEY, SHORTCUT_ADDED_SCHEMA, flush=False,
            )
            self._cache.set(SHORTCUT_ADDED_NS, BASELINE_STORES_KEY, [], flush=False)
            self._cache.set(SHORTCUT_ADDED_NS, MIGRATED_STORES_KEY, migrated, flush=False)
            self._cache.flush(SHORTCUT_ADDED_NS)
        except Exception:
            logger.debug("[MetadataService] recency schema migration skipped", exc_info=True)

    def _stamp_store_recency(
        self,
        store_games: list[Game],
        stamp_value: int,
        additions: set[str] | None,
    ) -> tuple[int, bool]:
        """Stamp ``stamp_value`` for games in one store not yet recorded."""
        newly_stamped = 0
        dirty = False
        for game in store_games:
            key = str(game.app_id)
            if self._cache.get(SHORTCUT_ADDED_NS, key) is not None:
                continue
            value = stamp_value if additions is None or game.store_game_id in additions else 0
            self._cache_set_safely(SHORTCUT_ADDED_NS, key, value)
            dirty = True
            if value > 0:
                newly_stamped += 1
        return newly_stamped, dirty

    def _read_recency_store_set(self, key: str) -> set[str]:
        raw = self._cache.get(SHORTCUT_ADDED_NS, key)
        return set(raw) if isinstance(raw, list) else set()

    def record_sync_recency(
        self, games: list[Game], *, now: int | None = None,
        additions: dict[str, list[str]] | None = None,
    ) -> int:
        """Stamp ``now`` for newly discovered games and ``0`` for bulk baselines."""
        self._ensure_recency_schema()
        by_store = _group_nonsteam_by_store(games)
        if not by_store:
            return 0
        stamp = int(time.time()) if now is None else int(now)
        baseline = self._read_recency_store_set(BASELINE_STORES_KEY)
        migrated = self._read_recency_store_set(MIGRATED_STORES_KEY)

        newly_stamped = 0
        dirty = False
        for store, store_games in by_store.items():
            is_first = store not in baseline
            added = (additions or {}).get(store)
            use_zero = added is None and is_first and (
                store in migrated or len(store_games) > INITIAL_STORE_NEW_CAP
            )
            if is_first:
                baseline.add(store)
                migrated.discard(store)
                dirty = True
            count, changed = self._stamp_store_recency(
                store_games, 0 if use_zero else stamp, set(added) if added is not None else None,
            )
            newly_stamped += count
            dirty = dirty or changed

        if dirty:
            self._cache_set_safely(SHORTCUT_ADDED_NS, BASELINE_STORES_KEY, sorted(baseline))
            self._cache_set_safely(SHORTCUT_ADDED_NS, MIGRATED_STORES_KEY, sorted(migrated))
            self._flush_deferred_caches()
        return newly_stamped

    def _usable_cached_steam_id(
        self, game: Game,
    ) -> tuple[bool, int | None]:
        """``(answered, steam_id)`` from the cache alone.

        A tuple rather than an optional int because there are three
        outcomes, and ``None`` is itself one of the answers: "searched
        already, and this title has no Steam counterpart". Collapsing that
        into "nothing cached" is what would send every known-absent game
        back to ``storesearch`` on every sync.

        A negative mapping only answers for the title it was searched under
        — see :func:`steam_appid_miss_stale`. Split out of
        ``_resolve_steam_id`` because that extra branch put it over the
        cognitive-complexity gate.
        """
        try:
            cached_id = self._cache.get(STEAM_REAL_APPID_NS, str(game.app_id))
        except Exception:
            logger.debug(
                "[Metadata] cached appid read failed for %s", game.app_id,
                exc_info=True,
            )
            return False, None
        if not isinstance(cached_id, int):
            return False, None
        if cached_id > 0:
            return True, cached_id
        if steam_appid_miss_stale(self._cache, game.app_id, game.title):
            return False, None
        return True, None

    async def _resolve_steam_id(
        self,
        game: Game,
        hint_steam_id: int | None,
        session: aiohttp.ClientSession | None = None,
        *,
        force: bool = False,
    ) -> int | None:
        """Return a valid Steam AppID for ``game`` — hint or cache or live search.

        ``force=True`` skips the cache read and re-searches (retrying
        negative entries and fixing wrong matches). The hint is still
        trusted — under force it comes from ``enrich()``'s own live
        storesearch this run, so honouring it avoids a duplicate call.
        When a forced re-search comes back empty but a positive mapping
        was cached, the cached mapping wins: an empty ``storesearch``
        is indistinguishable from a transient failure, and downgrading
        hundreds of good mappings to ``-1`` on a flaky network would be
        far worse than keeping a rare stale match.
        """
        if hint_steam_id is not None and hint_steam_id > 0:
            return hint_steam_id
        if not force:
            answered, cached_id = self._usable_cached_steam_id(game)
            if answered:
                return cached_id
        from unifideck.steam import library
        best: dict[str, Any] | None = None
        try:
            best = await library.search_store(
                game.title, config=self._config, session=session,
            )
        except Exception:
            logger.debug(
                "[Metadata] Steam search failed for %s", game.title,
            )
        raw = best.get("app_id") if best else None
        if isinstance(raw, int) and raw > 0:
            return raw
        if force:
            return self._cached_positive_steam_id(game.app_id)
        return None

    def _cached_positive_steam_id(self, app_id: int) -> int | None:
        """Cached positive shortcut → Steam-AppID mapping, or ``None``."""
        try:
            cached_id = self._cache.get(STEAM_REAL_APPID_NS, str(app_id))
        except Exception:
            return None
        if isinstance(cached_id, int) and cached_id > 0:
            return cached_id
        return None

    def _cache_set_safely(
        self, namespace: str, key: str, value: Any,
    ) -> None:
        """``cache.set`` that logs (at DEBUG) on failure instead of raising.

        Deferred write — every caller sits inside the per-game
        enrichment/backfill loops, so eager persistence would rewrite
        the growing namespace file once per key (O(n²) disk I/O over a
        big library). ``_flush_deferred_caches`` persists at the phase
        boundary; the store's auto-flush valve bounds crash loss.
        """
        try:
            self._cache.set(namespace, key, value, flush=False)
        except Exception:
            logger.debug(
                "[Metadata] cache set %s failed for %s",
                namespace, key,
            )

    def _flush_deferred_caches(self) -> None:
        """Persist every namespace the enrichment loops write deferred."""
        for namespace in (
            "metadata",
            STEAM_REAL_APPID_NS,
            STEAM_APPID_MISS_NS,
            STEAM_METADATA_NS,
            STEAM_REVIEWS_NS,
            SHORTCUT_ADDED_NS,
        ):
            try:
                self._cache.flush(namespace)
            except Exception:
                logger.debug(
                    "[Metadata] cache flush %s failed", namespace,
                )
