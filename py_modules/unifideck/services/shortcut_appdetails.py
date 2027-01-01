"""Project cached game metadata onto Steam shortcut details."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from unifideck.core.types import Game


def _format_appdetails_entry(game: Game, entry: dict[str, Any]) -> dict[str, Any] | None:
    """Project a composite ``metadata[store:game_id]`` record to Steam ``AppDetailsRaw``."""
    from unifideck.core.store_urls import store_game_url

    desc = str(entry.get("description") or entry.get("summary") or "").strip()
    orig = str(game.original_title or entry.get("original_title") or "").strip()
    if orig and orig != game.title:
        prefix = f"Original title: {orig}"
        desc = f"{prefix}\n\n{desc}" if desc else prefix
    dev = str(entry.get("developer") or "").strip()
    pub = str(entry.get("publisher") or "").strip()
    rel = str(entry.get("release_date") or "").strip()
    raw_genres = entry.get("genres")
    genres = (
        [{"id": idx + 1, "description": str(g)} for idx, g in enumerate(raw_genres) if g]
        if isinstance(raw_genres, list)
        else []
    )
    if not (desc or dev or pub or rel or genres):
        return None
    return {
        "name": game.title,
        "short_description": desc,
        "detailed_description": desc,
        "developers": [dev] if dev else [],
        "publishers": [pub] if pub else [],
        "release_date": {"date": rel} if rel else {},
        "genres": genres,
        "website": store_game_url(game.store, game.store_game_id, game.title, game.metadata),
    }


def build_shortcut_appdetails_map(
    cache: Any,
    games: list[Game],
) -> dict[str, dict[str, Any]]:
    """Build ``{str(unsigned_shortcut_appid): AppDetailsRaw}`` for Desktop Steam spoofing.

    Covers shortcuts that have no real Steam Store match (e.g. DLsite, JAST USA,
    FANZA/DMM) so Desktop Steam (Millennium) and Steam-Enhanced show their
    description, developer/circle, publisher, release date, and store link.
    """
    stores = getattr(cache, "_stores", None)
    if not isinstance(stores, dict):
        return {}
    meta_store = stores.get("metadata")
    meta_data = getattr(meta_store, "_data", None)
    if not isinstance(meta_data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for game in games:
        app_id = getattr(game, "app_id", 0)
        if not isinstance(app_id, int) or not app_id:
            continue
        entry = meta_data.get(f"{game.store}:{game.store_game_id}")
        if not isinstance(entry, dict) or entry.get("_negative"):
            continue
        shaped = _format_appdetails_entry(game, entry)
        if shaped is not None:
            out[str(app_id & 0xFFFFFFFF)] = shaped
    return out
