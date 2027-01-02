"""Japanese Win32 locale, installer promotion, and DLsite serial helpers.

Used by ``launcher/proton/handlers/generic.py`` when launching raw-exe
Windows titles (primarily DLsite and JAST USA releases).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path

from unifideck.launcher.frontend_bridge import launcher_toast
from unifideck.launcher.proton.infrastructure.core import ProtonLaunchPlan
from unifideck.launcher.proton.infrastructure.wineserver_reap import prefix_wine_pids
from unifideck.launcher.wine_registry import (
    merge_sections,
    read_sections,
    registry_is_writable,
)
from unifideck.services.shortcut.games_map import (
    GameMapEntry,
    format_games_map,
    parse_games_map,
)
from unifideck.stores.shared.install_markers import InstallMarkerStore

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[launcher.proton.jp_compat]"

_JP_ENGINE_SUFFIXES: tuple[str, ...] = (
    ".rgss3a", ".rgss2a", ".rgssad", ".wolf", ".xp3", ".ypf", ".pfs", ".mj",
    ".ald", ".ain", ".afa",
)
_JP_ENGINE_FILES: frozenset[str] = frozenset(
    {"aoi4.dll", "data.wolf", "bgi.exe", "data01000.arc", "sysprg.arc", "alicestart.ini"},
)
_JP_ENGINE_DLL_PREFIXES: tuple[str, ...] = ("rgss", "krkr")
_JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_JP_STORES: frozenset[str] = frozenset({"dlsite", "jastusa", "dmm"})
# DLsite and FANZA/DMM releases are Japanese by default; force the locale
# even when the folder has no recognisable Japanese engine markers.
_FORCE_JP_LOCALE_STORES: frozenset[str] = frozenset({"dlsite", "dmm"})

_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY: frozenset[str] = frozenset({"0", "false", "no", "off"})

_INSTALLER_STEM_RE = re.compile(
    r"(?:^|[^a-z])(?:setup|install(?:er)?)(?:$|[^a-z])",
    re.IGNORECASE,
)
_UTILITY_EXE_RE = re.compile(
    r"(?:unins|uninstall|setup|install|redist|vcredist|directx|dxsetup"
    r"|crash|report|helper|sandbox|crashpad|dotnet)",
    re.IGNORECASE,
)
_SCAN_PRUNE_DIRS: frozenset[str] = frozenset(
    {"_commonredist", "directx", "redist", "vcredist", "dotnet", "__macosx"},
)
_MARKER_SUBDIRS: dict[str, str] = {
    "dlsite": "dlsite_installed",
    "jastusa": "jastusa_installed",
    "dmm": "dmm_installed",
    "selfhosted": "selfhosted_installed",
}
_WINE_FONT_REPLACEMENTS_SECTION = r"Software\\Wine\\Fonts\\Replacements"
_JP_FONT_FAMILIES: tuple[str, ...] = (
    "MS Gothic",
    "MS PGothic",
    "MS UI Gothic",
    "MS Mincho",
    "MS PMincho",
    "Meiryo",
    "Meiryo UI",
    "Yu Gothic",
)
_HOST_CJK_FONT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "Noto Sans CJK JP"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "Noto Sans CJK JP"),
    ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", "Noto Sans CJK JP"),
    ("/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc", "Noto Sans CJK JP"),
    ("/usr/share/fonts/TTF/VL-Gothic-Regular.ttf", "VL Gothic"),
    ("/usr/share/fonts/truetype/takao-gothic/TakaoPGothic.ttf", "TakaoPGothic"),
    ("/usr/share/fonts/ipa-gothic/ipag.ttf", "IPAGothic"),
)


def _entry_is_jp_engine(name_low: str) -> bool:
    if name_low in _JP_ENGINE_FILES:
        return True
    if name_low.endswith(_JP_ENGINE_SUFFIXES):
        return True
    return name_low.endswith(".dll") and name_low.startswith(_JP_ENGINE_DLL_PREFIXES)


def _dir_has_jp_signals(directory: Path, *, check_jp_names: bool) -> bool:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        if _entry_is_jp_engine(entry.name.lower()):
            return True
        if check_jp_names and _JP_CHAR_RE.search(entry.name):
            return True
    return False


def needs_japanese_locale(exe_path: Path, store: str) -> bool:
    """True when *exe_path* belongs to a Japanese Win32 engine or JP folder."""
    game_dir = exe_path.parent
    if not game_dir.is_dir():
        return False
    check_jp_names = store in _JP_STORES
    if _dir_has_jp_signals(game_dir, check_jp_names=check_jp_names):
        return True
    for sub in ("System", "Data"):
        sub_dir = game_dir / sub
        if sub_dir.is_dir() and _dir_has_jp_signals(sub_dir, check_jp_names=False):
            return True
    return False


def _marker_wants_jp_compat(store: str, game_id: str) -> bool:
    subdir = _MARKER_SUBDIRS.get(store)
    if not subdir or not game_id:
        return False
    marker = InstallMarkerStore(subdir, log_tag="jp_compat").load(game_id)
    return bool(isinstance(marker, dict) and marker.get("jp_compat"))


def apply_jp_locale_env(env: dict[str, str], plan: ProtonLaunchPlan) -> None:
    """Set ``LANG``/``LC_ALL`` to ``ja_JP.UTF-8`` for Japanese games.

    DLsite and FANZA/DMM titles always get the Japanese locale.  Other stores
    need a detected Japanese engine, marker opt-in, or
    ``UNIFIDECK_JA_LOCALE=1``.  Honors ``UNIFIDECK_JA_LOCALE=0`` (opt-out) and
    any explicit ``LANG`` or ``LC_ALL`` in the user's launch options
    (``plan.context.env_overrides``).
    """
    overrides: dict[str, str] = getattr(plan.context, "env_overrides", None) or {}
    raw_flag = (
        overrides.get("UNIFIDECK_JA_LOCALE")
        or env.get("UNIFIDECK_JA_LOCALE")
        or ""
    ).strip().lower()
    if raw_flag in _FALSY:
        return
    if "LANG" in overrides or "LC_ALL" in overrides:
        return
    forced = (
        raw_flag in _TRUTHY
        or plan.context.store in _FORCE_JP_LOCALE_STORES
        or _marker_wants_jp_compat(plan.context.store, plan.context.game_id)
    )
    if not forced and not needs_japanese_locale(
        plan.context.exe_path, plan.context.store,
    ):
        return
    env["LANG"] = "ja_JP.UTF-8"
    env["LC_ALL"] = "ja_JP.UTF-8"
    logger.info(
        "%s enabling ja_JP.UTF-8 locale for %s (%s)",
        _LOG_PREFIX, plan.context.exe_path.name,
        "forced" if forced else "detected",
    )


def find_host_jp_font() -> tuple[Path, str] | None:
    """Locate an installed host Japanese CJK font and its Wine family name."""
    for raw_path, family in _HOST_CJK_FONT_CANDIDATES:
        candidate = Path(raw_path)
        if candidate.is_file():
            return candidate, family
    return None


def _seed_prefix_font_file(prefix_path: Path, font_path: Path) -> None:
    fonts_dir = prefix_path / "drive_c" / "windows" / "Fonts"
    if not fonts_dir.is_dir():
        return
    dest = fonts_dir / font_path.name
    if dest.exists() or dest.is_symlink():
        return
    try:
        dest.symlink_to(font_path)
    except OSError:
        try:
            shutil.copy2(font_path, dest)
        except OSError:
            pass


def ensure_jp_font_links(plan: ProtonLaunchPlan) -> bool:
    """Seed Wine JP font replacements in ``user.reg`` to prevent tofu boxes.

    Maps legacy Windows Japanese font names (``MS Gothic``, ``Meiryo``, etc.)
    to an installed host CJK font (e.g. ``Noto Sans CJK JP``) and links the
    font file into ``drive_c/windows/Fonts``. Preserves any user-configured
    font replacements already in ``user.reg``.
    """
    overrides: dict[str, str] = getattr(plan.context, "env_overrides", None) or {}
    raw_flag = (overrides.get("UNIFIDECK_JA_LOCALE") or "").strip().lower()
    if raw_flag in _FALSY:
        return False
    if (
        raw_flag not in _TRUTHY
        and not _marker_wants_jp_compat(plan.context.store, plan.context.game_id)
        and not needs_japanese_locale(plan.context.exe_path, plan.context.store)
    ):
        return False
    found = find_host_jp_font()
    if found is None:
        return False
    font_path, family = found
    live_pids = len(prefix_wine_pids(plan.prefix_path))
    if not registry_is_writable(plan.prefix_path, live_pids):
        return False

    _seed_prefix_font_file(plan.prefix_path, font_path)
    existing = (
        read_sections(plan.prefix_path, (_WINE_FONT_REPLACEMENTS_SECTION,)).get(
            _WINE_FONT_REPLACEMENTS_SECTION,
        )
        or ""
    )
    missing_lines = [
        f'"{win_font}"="{family}"'
        for win_font in _JP_FONT_FAMILIES
        if f'"{win_font.lower()}"=' not in existing.lower()
    ]
    if not missing_lines:
        return False
    if existing:
        section_text = existing.rstrip("\n") + "\n" + "\n".join(missing_lines) + "\n"
    else:
        section_text = (
            f"\n[{_WINE_FONT_REPLACEMENTS_SECTION}]\n"
            + "\n".join(missing_lines)
            + "\n"
        )
    if merge_sections(plan.prefix_path, {_WINE_FONT_REPLACEMENTS_SECTION: section_text}):
        logger.info(
            "%s seeded %d Wine JP font replacement(s) -> %s in prefix=%s",
            _LOG_PREFIX, len(missing_lines), family, plan.prefix_path,
        )
        return True
    return False


def is_windows_installer_exe(exe_path: Path, store: str) -> bool:
    """True when *exe_path* is a fallback Windows setup installer for DLsite/JAST."""
    if store not in _MARKER_SUBDIRS:
        return False
    if exe_path.suffix.lower() != ".exe":
        return False
    return bool(_INSTALLER_STEM_RE.search(exe_path.stem))


def installer_scan_roots(plan: ProtonLaunchPlan) -> list[Path]:
    """Candidate directories where a Windows setup installer writes the game."""
    drive_c = plan.prefix_path / "drive_c"
    candidates = [
        drive_c / "Program Files",
        drive_c / "Program Files (x86)",
        drive_c / "Games",
        plan.context.exe_path.parent,
    ]
    roots: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        if not path.is_dir():
            continue
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return roots


def snapshot_prefix_exes(roots: list[Path]) -> set[Path]:
    """Collect existing ``.exe`` paths under *roots* before an installer runs."""
    found: set[Path] = set()
    for root in roots:
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in _SCAN_PRUNE_DIRS]
            for fname in files:
                if fname.lower().endswith(".exe"):
                    found.add((Path(dirpath) / fname).resolve())
    return found


def _score_installed_exe(exe: Path, root: Path) -> tuple[float, float, str]:
    try:
        depth = len(exe.relative_to(root).parts)
    except ValueError:
        depth = 5
    try:
        size = float(exe.stat().st_size)
    except OSError:
        size = 0.0
    depth_score = float(max(0, 4 - depth))
    return (depth_score, size, str(exe))


def find_newly_installed_exe(
    roots: list[Path],
    before: set[Path],
) -> Path | None:
    """Locate the best newly created playable ``.exe`` after an installer exits."""
    scored: list[tuple[tuple[float, float, str], Path]] = []
    for root in roots:
        for exe in snapshot_prefix_exes([root]):
            if exe in before:
                continue
            if _UTILITY_EXE_RE.search(exe.stem):
                continue
            scored.append((_score_installed_exe(exe, root), exe))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def _resolve_games_map_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        candidate = Path(xdg) / "unifideck" / "games.map"
        if candidate.is_file():
            return candidate
    return Path.home() / ".local" / "share" / "unifideck" / "games.map"


def _update_games_map_exe(game_key: str, new_exe: Path) -> bool:
    map_path = _resolve_games_map_path()
    if not map_path.is_file():
        return False
    try:
        entries = parse_games_map(map_path.read_text(encoding="utf-8"))
        existing = entries.get(game_key)
        if existing is None:
            return False
        entries[game_key] = GameMapEntry(
            exe=str(new_exe),
            work_dir=existing.work_dir,
            app_id=existing.app_id,
        )
        tmp = map_path.with_suffix(".map.tmp")
        tmp.write_text(format_games_map(entries), encoding="utf-8")
        tmp.replace(map_path)
        return True
    except OSError as exc:
        logger.warning("%s could not update games.map for %s: %s", _LOG_PREFIX, game_key, exc)
        return False


def promote_installed_exe(plan: ProtonLaunchPlan, new_exe: Path) -> bool:
    """Point marker + ``games.map`` to *new_exe* so future launches skip Setup."""
    store = plan.context.store
    subdir = _MARKER_SUBDIRS.get(store)
    if not subdir:
        return False
    markers = InstallMarkerStore(subdir, log_tag=f"{store}_installer_promote")
    record = markers.load(plan.context.game_id)
    updated_marker = False
    if record is not None:
        record["exe_path"] = str(new_exe)
        markers.save(plan.context.game_id, record)
        updated_marker = True
    updated_map = _update_games_map_exe(plan.context.game_key, new_exe)
    if updated_marker or updated_map:
        logger.info(
            "%s promoted %s launch target to %s (marker=%s map=%s)",
            _LOG_PREFIX, plan.context.game_key, new_exe, updated_marker, updated_map,
        )
        launcher_toast(
            "toasts.launcher.installerPromoted",
            i18n_title_key="toasts.header.gameSetup",
            duration_ms=6000,
        )
        return True
    return False


def _read_first_serial(serial_file: Path) -> str | None:
    try:
        lines = serial_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if ":" in line:
            _, _, value = line.partition(":")
            cleaned = value.strip()
            if cleaned:
                return cleaned
        return line
    return None


def _find_dlsite_serial_file(plan: ProtonLaunchPlan) -> Path | None:
    candidates = [
        plan.context.exe_path.parent / ".unifideck_serial.txt",
        plan.context.work_dir / ".unifideck_serial.txt",
        plan.context.exe_path.parent.parent / ".unifideck_serial.txt",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def maybe_toast_dlsite_serial(plan: ProtonLaunchPlan) -> None:
    """Show the DLsite serial key in Gaming Mode when ``.unifideck_serial.txt`` exists."""
    if plan.context.store != "dlsite":
        return
    serial_file = _find_dlsite_serial_file(plan)
    if serial_file is None:
        return
    serial_value = _read_first_serial(serial_file)
    if not serial_value:
        return
    logger.info(
        "%s surfacing saved DLsite serial toast for %s",
        _LOG_PREFIX, plan.context.game_key,
    )
    launcher_toast(
        "toasts.dlsite.serialReminder",
        i18n_title_key="toasts.header.dlsite",
        i18n_params={"serial": serial_value},
        duration_ms=12000,
    )
