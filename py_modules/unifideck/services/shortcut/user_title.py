"""Keep a shortcut name the user chose — sync must not undo a rename.

A user renames a game through Steam's own shortcut properties, and Steam
writes that name to ``AppName`` in ``shortcuts.vdf``. Reconcile used to write
``game.title`` over it on every pass, so the rename lasted until the next
sync. That was every sync, not just Force Sync, because the registry-reclaim
path runs for every registered game (see ``_sync_one_game``).

The registry already records the title we last wrote for each game. That is
what tells a rename apart from a stale name:

* ``AppName`` equals the recorded title — nobody touched it since we wrote
  it, so it follows the store (a store-side title fix still reaches Steam).
* ``AppName`` differs from the recorded title — the user changed it, so it
  stays.

The registry keeps recording the *store* title, never the user's name. If it
recorded the user's name, the next sync would see the two match and write the
store title straight back.

With no recorded title there is nothing to compare against, so the store
title wins. That covers a first sync and a registry lost to a reinstall:
a rename may then be lost once, but a stale name is never frozen in place.
"""

from __future__ import annotations

from typing import Any

from unifideck.core.title_localization import strip_promo_tags


def resolve_app_name(
    current: Any,
    last_written: str | None,
    store_title: str,
    *,
    original_title: str | None = None,
) -> str:
    """The ``AppName`` reconcile should leave on a shortcut.

    *current* is the entry's ``AppName`` as Steam left it, *last_written*
    the title the registry recorded on the previous pass, *store_title*
    what the store reports now. If Steam flushed its in-memory copy of
    ``shortcuts.vdf`` back over disk, ``current`` may revert to
    ``original_title`` even though ``last_written`` already holds the
    translated title — treat that as untranslated store text rather than
    a manual user rename.
    """
    if not isinstance(current, str) or not current.strip():
        return store_title
    if last_written is None or current == last_written:
        return store_title
    if original_title and (
        current == original_title or current == strip_promo_tags(original_title)
    ):
        return store_title
    return current


def get_registered_title(
    registry: dict[str, dict[str, Any]], key: str,
) -> str | None:
    """The title the registry recorded for *key*, if it recorded one."""
    entry = registry.get(key)
    if not isinstance(entry, dict):
        return None
    title = entry.get("title")
    return title if isinstance(title, str) and title else None


def sync_shortcut_title(
    entry: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    key: str,
    app_id: int,
    store_title: str,
    *,
    original_title: str | None = None,
) -> bool:
    """Update ``entry['AppName']`` when the store/translated title changed.

    Preserves manual Steam renames via :func:`resolve_app_name`.
    """
    from .registry import register

    current = entry.get("AppName")
    resolved = resolve_app_name(
        current,
        get_registered_title(registry, key),
        store_title,
        original_title=original_title,
    )
    if resolved == current:
        return False
    entry["AppName"] = resolved
    register(registry, key, app_id, store_title)
    return True


def count_renamed_shortcuts(
    prev_shortcuts: dict[str, Any], curr_shortcuts: dict[str, Any],
) -> int:
    """Count existing shortcuts whose ``AppName`` changed during reconcile."""
    prev_map = prev_shortcuts.get("shortcuts")
    curr_map = curr_shortcuts.get("shortcuts")
    if not isinstance(prev_map, dict) or not isinstance(curr_map, dict):
        return 0
    prev_by_id = {
        entry.get("appid"): entry.get("AppName")
        for entry in prev_map.values()
        if isinstance(entry, dict) and entry.get("appid") is not None
    }
    return sum(
        1
        for entry in curr_map.values()
        if isinstance(entry, dict)
        and entry.get("appid") in prev_by_id
        and entry.get("AppName") != prev_by_id[entry.get("appid")]
    )


async def persist_reconcile_state(
    svc: Any,
    counts: dict[str, int],
    registry: dict[str, Any],
    registry_path: Any,
    prev_shortcuts: dict[str, Any],
    prev_games_map: dict[str, Any],
    prev_registry: dict[str, Any],
) -> None:
    """Persist shortcuts.vdf, games.map, and registry only when changed."""
    from .registry import save_registry

    counts["renamed"] = count_renamed_shortcuts(prev_shortcuts, svc._shortcuts)
    shortcuts_changed = svc._shortcuts != prev_shortcuts
    vdf_changed = shortcuts_changed or svc._games_map != prev_games_map
    if vdf_changed and (
        counts["added"] or counts["removed"] or counts["reclaimed"] or shortcuts_changed
    ):
        await svc._save_all()
    if (counts["added"] or counts["reclaimed"] or shortcuts_changed) and registry != prev_registry:
        save_registry(registry, registry_path)


def sync_existing_shortcut_entry(
    svc: Any,
    entry: dict[str, Any],
    registry: dict[str, Any],
    game: Any,
    key: str,
    app_id: int,
    launcher: str,
    *,
    force: bool,
    record_existing: bool = False,
) -> None:
    """Apply force update or non-force retroactive title sync to an existing shortcut."""
    from .registry import register

    if force:
        svc._update_existing_shortcut(
            entry, game, app_id, launcher,
            last_written_title=get_registered_title(registry, key),
        )
        register(registry, key, app_id, game.title)
        return
    if record_existing:
        register(registry, key, app_id, entry.get("AppName") or game.title)
        return
    sync_shortcut_title(
        entry,
        registry,
        key,
        app_id,
        game.title,
        original_title=getattr(game, "original_title", None),
    )
