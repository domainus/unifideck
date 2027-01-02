"""Engine-aware save-folder resolution for iroh peer save sync (all stores)."""

from __future__ import annotations

import logging
import os
import platform
from pathlib import Path
from typing import Any, NamedTuple

from unifideck.launcher.proton.infrastructure.prefix_layout import resolve_drive_c
from unifideck.services.cloud_save.path_resolver import find_save_dir_by_title
from unifideck.services.cloud_save.save_location_resolver import (
    _install_path_from_games_map,
    resolve_save_dir,
)

logger = logging.getLogger(__name__)

#: RGSS (RPG Maker XP / VX / VX Ace) stores saves directly in the game root.
#: Passing these globs to ``unifideck-iroh`` syncs ONLY save files and never
#: the multi-hundred-MB ``Game.rgss3a`` / ``Audio`` / ``Graphics`` assets.
RGSS_SAVE_GLOBS: tuple[str, ...] = (
    "Save*.rvdata2",
    "Save*.rvdata",
    "Save*.rxdata",
    "Global.rvdata2",
    "System.rvdata2",
)

_RGSS_ARCHIVE_SUFFIXES: tuple[str, ...] = (".rgss3a", ".rgss2a", ".rgssad")
_DEDICATED_SAVE_SUBDIRS: tuple[str, ...] = (
    "www/save",
    "save",
    "Save",
    "Saves",
    "savedata",
    "SaveData",
    "UserData",
)


class SaveTarget(NamedTuple):
    """Resolved save location plus optional filename globs for root-save engines."""

    save_dir: str
    include_globs: tuple[str, ...] = ()


def _mapped_game(store: str, game_id: str, config: Any) -> Any:
    try:
        from unifideck.services.shortcut.games_map import parse_games_map
        from unifideck.utils.paths import get_games_map_path

        path = get_games_map_path(config)
        if not path or not os.path.isfile(path):
            return None
        mapping = parse_games_map(Path(path).read_text(encoding="utf-8"))
        return mapping.get(f"{store}:{game_id}")
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _exe_parent_from_games_map(store: str, game_id: str, config: Any) -> str:
    try:
        entry = _mapped_game(store, game_id, config)
        if entry and entry.exe and Path(entry.exe).parent.is_dir():
            return str(Path(entry.exe).parent)
    except Exception:
        return ""
    return ""


def _dir_is_rgss(directory: Path) -> bool:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        low = entry.name.lower()
        if low.endswith(_RGSS_ARCHIVE_SUFFIXES):
            return True
        if low.startswith("rgss") and low.endswith(".dll"):
            return True
    system_dir = directory / "System"
    if system_dir.is_dir():
        return any(
            p.name.lower().startswith("rgss") and p.name.lower().endswith(".dll")
            for p in system_dir.iterdir()
        )
    return False


def _detect_in_install_dir(base_dir: Path) -> SaveTarget | None:
    if not base_dir.is_dir():
        return None
    for rel in _DEDICATED_SAVE_SUBDIRS:
        candidate = base_dir / rel
        if candidate.is_dir():
            return SaveTarget(str(candidate))
    if (base_dir / "RPG_RT.ldb").is_file():
        return SaveTarget(str(base_dir), ("Save*.lsd", "save*.lsd", "Save*.LSD"))
    if _dir_is_rgss(base_dir):
        return SaveTarget(str(base_dir), RGSS_SAVE_GLOBS)
    # RPG Maker MV / MZ create ``www/save`` or ``save`` only after the first save;
    # detect them proactively so auto-pull on a fresh install lands in the right folder.
    if (base_dir / "www" / "index.html").is_file():
        return SaveTarget(str(base_dir / "www" / "save"))
    if (base_dir / "data" / "System.json").is_file() and (base_dir / "js").is_dir():
        return SaveTarget(str(base_dir / "save"))
    return None


def _alnum_lower(value: str) -> str:
    return "".join(ch.lower() for ch in value if ch.isalnum())


def _match_renpy_under(root: Path, norm_title: str) -> str | None:
    if not root.is_dir():
        return None
    for child in root.iterdir():
        if not child.is_dir() or child.name == "persistent":
            continue
        cname = _alnum_lower(child.name)
        if cname and (norm_title in cname or cname in norm_title):
            return str(child)
    return None


def _detect_renpy_save_dir(drive_c: Path | None, title: str) -> str | None:
    norm = _alnum_lower(title)
    if len(norm) < 3:
        return None
    roots: list[Path] = [Path.home() / ".renpy"]
    if platform.system() == "Darwin":
        roots.insert(0, Path.home() / "Library" / "RenPy")
    if drive_c is not None:
        roots.insert(
            0,
            drive_c / "users" / "steamuser" / "AppData" / "Roaming" / "RenPy",
        )
    for root in roots:
        matched = _match_renpy_under(root, norm)
        if matched:
            return matched
    return None


def _native_os_save_roots() -> list[Path]:
    """Candidate user-data parent directories for native macOS/Linux games."""
    home = Path.home()
    if platform.system() == "Darwin":
        return [
            home / "Library" / "Application Support",
            home / "Library" / "Saved Application State",
            home / "Documents",
            home / "Documents" / "My Games",
        ]
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    return [xdg_data, xdg_cfg, home / "Documents" / "My Games"]


def _match_child_dir(child: Path, norm_title: str) -> str | None:
    if not child.is_dir() or child.name.startswith("."):
        return None
    cname = _alnum_lower(child.name)
    if len(cname) < 3:
        return None
    if cname == norm_title or (len(norm_title) >= 5 and norm_title in cname):
        return str(child)
    if len(norm_title) >= 5:
        return _match_exact_subdir(child, norm_title)
    return None


def _match_native_dir_under(root: Path, norm_title: str) -> str | None:
    if not root.is_dir():
        return None
    try:
        children = list(root.iterdir())
    except OSError:
        return None
    for child in children:
        matched = _match_child_dir(child, norm_title)
        if matched:
            return matched
    return None


def _match_exact_subdir(parent: Path, norm_title: str) -> str | None:
    try:
        sub_entries = list(parent.iterdir())
    except OSError:
        return None
    for sub in sub_entries:
        if sub.is_dir() and _alnum_lower(sub.name) == norm_title:
            return str(sub)
    return None


def _detect_native_os_save_target(title: str) -> SaveTarget | None:
    """Locate a native macOS or Linux save directory matching *title*."""
    norm = _alnum_lower(title)
    if len(norm) < 3:
        return None
    renpy = _detect_renpy_save_dir(None, title)
    if renpy:
        return SaveTarget(renpy)
    for root in _native_os_save_roots():
        matched = _match_native_dir_under(root, norm)
        if matched:
            return SaveTarget(matched)
    return None


def _resolve_install_roots(
    store: str, game_id: str, config: Any, fallback: str,
) -> list[Path]:
    roots: list[Path] = []
    for raw in (
        _exe_parent_from_games_map(store, game_id, config),
        _install_path_from_games_map(store, game_id, config),
    ):
        if not raw:
            continue
        p = Path(raw)
        if p.is_dir() and p not in roots:
            roots.append(p)
    if not roots and fallback and Path(fallback).is_absolute():
        roots.append(Path(fallback))
    return roots


def _detect_prefix_save_target(prefix_root: Path, title: str) -> SaveTarget | None:
    drive_c = resolve_drive_c(prefix_root)
    renpy = _detect_renpy_save_dir(drive_c, title)
    if renpy:
        return SaveTarget(renpy)
    if drive_c is not None and title:
        by_title = find_save_dir_by_title(drive_c, title)
        if by_title:
            return SaveTarget(by_title)
    return None


def _detect_in_roots(roots: list[Path]) -> SaveTarget | None:
    for root in roots:
        detected = _detect_in_install_dir(root)
        if detected is not None:
            return detected
    return None


def _steam_paths_for(game_id: str) -> tuple[str, str, str, str]:
    """Return ``(manual_save_path, install_path, compat_pfx, title)``."""
    from .iroh_steam_games import (
        find_installed_steam_game,
        is_tracked_steam_game,
    )

    tracked = is_tracked_steam_game(game_id) or {}
    manual = str(tracked.get("save_path") or "")
    install_path = str(tracked.get("install_path") or "")
    compat_pfx = str(tracked.get("compatdata_path") or "")
    title = str(tracked.get("title") or "")
    if install_path or compat_pfx:
        return manual, install_path, compat_pfx, title
    found = find_installed_steam_game(str(game_id))
    if not found:
        return manual, "", "", title
    return (
        manual,
        str(found.get("install_path") or ""),
        str(found.get("compatdata_path") or ""),
        title or str(found.get("title") or ""),
    )


def _detect_steam_compat_save(compat_pfx: str, title: str) -> SaveTarget | None:
    if not compat_pfx:
        return None
    drive_c = Path(compat_pfx) / "drive_c"
    if not drive_c.is_dir():
        return None
    renpy = _detect_renpy_save_dir(drive_c, title)
    if renpy:
        return SaveTarget(renpy)
    by_title = find_save_dir_by_title(drive_c, title) if title else None
    return SaveTarget(by_title) if by_title else None


def _resolve_steam_target(
    game_id: str, config: Any, cache: Any,
) -> SaveTarget | None:
    """Resolve save folder for an opted-in native Steam game."""
    manual, install_path, compat_pfx, title = _steam_paths_for(game_id)
    if manual:
        return SaveTarget(manual)
    enriched = resolve_save_dir(
        "steam",
        game_id,
        prefix_path=compat_pfx,
        install_path=install_path,
        config=config,
        cache=cache,
    )
    if enriched:
        return SaveTarget(enriched)
    in_install = _detect_in_install_dir(Path(install_path)) if install_path else None
    return (
        in_install
        or _detect_steam_compat_save(compat_pfx, title)
        or (_detect_native_os_save_target(title) if title else None)
    )


def mirror_glob_files(
    local_dir: str, mirror_dir: str, include_globs: tuple[str, ...],
) -> int:
    """Copy only glob-matched save files from *local_dir* into *mirror_dir*.

    Used for root-save engines (such as RPG Maker XP/VX/VX Ace) where
    ``local_dir`` is the multi-GB game install directory so mirroring never
    copies ``Game.rgss3a`` / ``Audio`` / ``Graphics`` assets.
    """
    import fnmatch
    import shutil

    src_root = Path(local_dir)
    if not src_root.is_dir():
        return 0
    matched: list[Path] = []
    for entry in src_root.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        name = entry.name
        if any(fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatch(name, pat) for pat in include_globs):
            matched.append(entry)
    if not matched:
        return 0
    dest_root = Path(mirror_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    for src in matched:
        shutil.copy2(src, dest_root / src.name)
    return len(matched)


def _save_prefix(store: str, game_id: str, local_save_root: str, config: Any) -> Path:
    prefix_root = Path(local_save_root).parent / "prefixes" / game_id
    if platform.system() == "Darwin":
        entry = _mapped_game(store, game_id, config)
        if entry and entry.app_id and entry.exe.lower().endswith(".exe"):
            from unifideck.services.shortcut.notproton import compat_dir
            pfx = compat_dir(entry.app_id) / "pfx"
            if (pfx / "drive_c").is_dir():
                prefix_root = pfx
    return prefix_root


def _native_strategy_target(native_strategy: Any, game_id: str) -> SaveTarget | None:
    if native_strategy is None:
        return None
    target_resolver = getattr(native_strategy, "resolve_target", None)
    if callable(target_resolver):
        native_target = target_resolver(game_id)
        if isinstance(native_target, SaveTarget):
            return native_target
    if native_dir := native_strategy.get_local_save_dir(game_id):
        return SaveTarget(str(native_dir))
    return None


def resolve_iroh_save_target(
    store: str,
    game_id: str,
    *,
    local_save_root: str,
    config: Any = None,
    cache: Any = None,
    native_strategy: Any = None,
    title: str = "",
    install_path: str = "",
) -> SaveTarget | None:
    """Resolve the best local save folder (and optional globs) for any store."""
    if config and config.get(f"games.{game_id}.save_path"):
        return SaveTarget(str(config.get(f"games.{game_id}.save_path")))

    if store == "steam":
        return _resolve_steam_target(game_id, config, cache)

    if native_target := _native_strategy_target(native_strategy, game_id):
        return native_target

    prefix_root = _save_prefix(store, game_id, local_save_root, config)
    install_roots = _resolve_install_roots(store, game_id, config, install_path)
    enriched = resolve_save_dir(
        store,
        game_id,
        prefix_path=str(prefix_root),
        install_path=str(install_roots[0]) if install_roots else "",
        config=config,
        cache=cache,
    )
    if enriched and Path(enriched).is_dir():
        return SaveTarget(enriched)

    if not title and config:
        title = str(config.get(f"games.{game_id}.title") or "")
    return _fallback_save_target(install_roots, prefix_root, enriched, title)


def _fallback_save_target(
    install_roots: list[Path], prefix_root: Path, enriched: str | None, title: str,
) -> SaveTarget | None:
    return (
        _detect_in_roots(install_roots)
        or _detect_prefix_save_target(prefix_root, title)
        or (SaveTarget(enriched) if enriched else None)
        or (_detect_native_os_save_target(title) if title else None)
    )
