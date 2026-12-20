"""Opt-in iroh save syncing for native Steam games lacking Steam Cloud."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import struct
from pathlib import Path
from typing import Any

from .iroh_client import iroh_data_dir

logger = logging.getLogger(__name__)

_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"')
_ACF_FIELD_RE = re.compile(r'"(appid|name|installdir)"\s+"([^"]*)"', re.IGNORECASE)
_TOOL_NAME_PREFIXES: tuple[str, ...] = (
    "Proton ",
    "Proton-",
    "Steam Linux Runtime",
    "Steamworks Common Redistributables",
    "SteamVR",
)
_TOOL_APP_IDS: frozenset[str] = frozenset({"228980", "1070560", "1391110", "1628350"})


def _tracked_path() -> Path:
    return iroh_data_dir() / "steam_games.json"


def _is_steam_runtime_tool(app_id: str, title: str) -> bool:
    if app_id in _TOOL_APP_IDS:
        return True
    return title.startswith(_TOOL_NAME_PREFIXES)


def _paths_from_libraryfolders(vdf_path: Path) -> list[Path]:
    if not vdf_path.is_file():
        return []
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[Path] = []
    for raw in _VDF_PATH_RE.findall(text):
        cleaned = raw.replace("\\\\", "/")
        candidate = Path(cleaned)
        if (candidate / "steamapps").is_dir():
            out.append(candidate)
    return out


def steam_library_roots() -> list[Path]:
    """Return deduplicated Steam library roots (internal + SD cards)."""
    home = Path.home()
    defaults = [
        home / ".local" / "share" / "Steam",
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / "Library" / "Application Support" / "Steam",
    ]
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        if not (p / "steamapps").is_dir():
            return
        resolved = p.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    for base in defaults:
        _add(base)
        for lib in _paths_from_libraryfolders(base / "steamapps" / "libraryfolders.vdf"):
            _add(lib)

    media_root = Path("/run/media")
    if media_root.is_dir():
        with contextlib.suppress(OSError):
            for mount in media_root.glob("*/*"):
                _add(mount)
                _add(mount / "SteamLibrary")
    return roots


def _parse_appmanifest(acf_path: Path, lib_root: Path) -> dict[str, Any] | None:
    try:
        text = acf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fields = {k.lower(): v for k, v in _ACF_FIELD_RE.findall(text)}
    app_id = fields.get("appid", "").strip()
    title = fields.get("name", "").strip()
    installdir = fields.get("installdir", "").strip()
    if not app_id or not title or _is_steam_runtime_tool(app_id, title):
        return None
    install_path = lib_root / "steamapps" / "common" / installdir if installdir else Path()
    compat_pfx = _find_compatdata_pfx(app_id, lib_root)
    return {
        "app_id": app_id,
        "title": title,
        "library_root": str(lib_root),
        "install_path": str(install_path) if installdir and install_path.is_dir() else "",
        "compatdata_path": str(compat_pfx) if compat_pfx else "",
    }


def _find_compatdata_pfx(app_id: str, preferred_lib: Path) -> Path | None:
    candidates = [
        preferred_lib / "steamapps" / "compatdata" / app_id / "pfx",
        Path.home() / ".local" / "share" / "Steam" / "steamapps" / "compatdata" / app_id / "pfx",
        Path.home() / ".steam" / "steam" / "steamapps" / "compatdata" / app_id / "pfx",
    ]
    for pfx in candidates:
        if pfx.is_dir():
            return pfx
    return None


_APPINFO_MAGIC_V29 = 0x07564429
_APPINFO_ENTRY_HEADER_BYTES = 60


def _read_appinfo_strings(raw: bytes, str_off: int) -> list[str]:
    if str_off <= 0 or str_off + 4 > len(raw):
        return []
    count = struct.unpack_from("<I", raw, str_off)[0]
    pos = str_off + 4
    strings: list[str] = []
    for _ in range(count):
        end = raw.find(b"\x00", pos)
        if end < 0:
            break
        strings.append(raw[pos:end].decode("utf-8", "replace"))
        pos = end + 1
    return strings


def _parse_bin_vdf(
    buf: bytes, pos: int, end: int, strings: list[str],
) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    while pos < end:
        tag = buf[pos]
        pos += 1
        if tag == 0x08:
            return out, pos
        if pos + 4 > end:
            return out, end
        kidx = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
        key = strings[kidx] if kidx < len(strings) else ""
        val, pos = _read_bin_vdf_value(buf, pos, end, tag, strings)
        if val is _BIN_VDF_STOP:
            return out, end
        out[key] = val
    return out, pos


_BIN_VDF_STOP = object()


def _read_bin_vdf_value(
    buf: bytes, pos: int, end: int, tag: int, strings: list[str],
) -> tuple[Any, int]:
    if tag == 0x00:
        return _parse_bin_vdf(buf, pos, end, strings)
    if tag == 0x01:
        z = buf.find(b"\x00", pos, end)
        if z < 0:
            return _BIN_VDF_STOP, end
        return buf[pos:z].decode("utf-8", "replace"), z + 1
    if tag == 0x02 and pos + 4 <= end:
        return struct.unpack_from("<i", buf, pos)[0], pos + 4
    if tag == 0x03 and pos + 4 <= end:
        return 0.0, pos + 4
    if tag == 0x07 and pos + 8 <= end:
        return 0, pos + 8
    return _BIN_VDF_STOP, end


def _ufs_has_cloud(ufs: Any) -> bool:
    if not isinstance(ufs, dict) or not ufs:
        return False
    try:
        if int(str(ufs.get("quota") or "0")) > 0:
            return True
    except ValueError:
        pass
    savefiles = ufs.get("savefiles")
    return isinstance(savefiles, dict) and bool(savefiles)


def _scan_appinfo_cloud_apps(
    appinfo_path: Path, target_ids: set[int] | None,
) -> set[str]:
    try:
        raw = appinfo_path.read_bytes()
    except OSError:
        return set()
    if len(raw) < 16:
        return set()
    magic = struct.unpack_from("<I", raw, 0)[0]
    if magic != _APPINFO_MAGIC_V29:
        return set()
    strings = _read_appinfo_strings(raw, struct.unpack_from("<Q", raw, 8)[0])
    if not strings:
        return set()
    return _walk_appinfo_entries(raw, 16, strings, target_ids)


def _walk_appinfo_entries(
    raw: bytes, start: int, strings: list[str], target_ids: set[int] | None,
) -> set[str]:
    cloud_ids: set[str] = set()
    pos = start
    limit = len(raw)
    while pos + 8 <= limit:
        app_id, size = struct.unpack_from("<II", raw, pos)
        pos += 8
        if app_id == 0:
            break
        entry_end = pos + size
        if entry_end > limit:
            break
        if target_ids is None or app_id in target_ids:
            kv, _ = _parse_bin_vdf(raw, pos + _APPINFO_ENTRY_HEADER_BYTES, entry_end, strings)
            appinfo = kv.get("appinfo", kv)
            if isinstance(appinfo, dict) and _ufs_has_cloud(appinfo.get("ufs")):
                cloud_ids.add(str(app_id))
        pos = entry_end
    return cloud_ids


def _scan_remotecache_apps(root: Path) -> set[str]:
    found: set[str] = set()
    userdata = root / "userdata"
    if not userdata.is_dir():
        return found
    with contextlib.suppress(OSError):
        for cache_file in userdata.glob("*/*/remotecache.vdf"):
            if cache_file.is_file() and cache_file.stat().st_size > 20:
                aid = cache_file.parent.name
                if aid.isdigit():
                    found.add(aid)
    return found


def detect_steam_cloud_apps(
    app_ids: list[str] | None = None,
    steam_roots: list[Path] | None = None,
) -> set[str]:
    """Return Steam AppIDs that support Steam Cloud (via ``appinfo.vdf`` + ``remotecache.vdf``)."""
    roots = steam_roots if steam_roots is not None else steam_library_roots()
    target_ids = {int(a) for a in app_ids if str(a).isdigit()} if app_ids else None
    cloud: set[str] = set()
    for root in roots:
        appinfo = root / "appcache" / "appinfo.vdf"
        if appinfo.is_file():
            cloud.update(_scan_appinfo_cloud_apps(appinfo, target_ids))
        cloud.update(_scan_remotecache_apps(root))
    return cloud


def find_steam_compatdata_dir(app_id: str) -> Path | None:
    """Return ``.../steamapps/compatdata/<app_id>`` across all Steam libraries."""
    for root in steam_library_roots():
        candidate = root / "steamapps" / "compatdata" / str(app_id)
        if candidate.is_dir():
            return candidate
    return None


def find_installed_steam_game(app_id: str) -> dict[str, Any] | None:
    """Directly locate one installed Steam game by ``appmanifest_<id>.acf``."""
    cleaned = str(app_id).strip()
    if not cleaned:
        return None
    manifest_name = f"appmanifest_{cleaned}.acf"
    for lib in steam_library_roots():
        acf = lib / "steamapps" / manifest_name
        if acf.is_file():
            entry = _parse_appmanifest(acf, lib)
            if entry is not None:
                return entry
    return None


def discover_installed_steam_games() -> list[dict[str, Any]]:
    """Scan all Steam library roots for installed native Steam games."""
    by_id: dict[str, dict[str, Any]] = {}
    for lib in steam_library_roots():
        steamapps = lib / "steamapps"
        with contextlib.suppress(OSError):
            for acf in steamapps.glob("appmanifest_*.acf"):
                entry = _parse_appmanifest(acf, lib)
                if entry is not None and entry["app_id"] not in by_id:
                    by_id[entry["app_id"]] = entry
    return sorted(by_id.values(), key=lambda item: str(item["title"]).lower())


_TRACKED_CACHE: tuple[tuple[str, int, int], dict[str, dict[str, Any]]] | None = None


def load_tracked_steam_games() -> dict[str, dict[str, Any]]:
    """Load manually opted-in native Steam games tracked for iroh save sync."""
    global _TRACKED_CACHE
    path = _tracked_path()
    try:
        st = path.stat()
    except OSError:
        _TRACKED_CACHE = None
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _TRACKED_CACHE is not None and _TRACKED_CACHE[0] == key:
        return dict(_TRACKED_CACHE[1])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            parsed = {
                str(k): v for k, v in raw.items() if isinstance(v, dict)
            }
            _TRACKED_CACHE = (key, parsed)
            return dict(parsed)
    except (OSError, ValueError):
        return {}
    return {}


def save_tracked_steam_games(entries: dict[str, dict[str, Any]]) -> None:
    global _TRACKED_CACHE
    path = _tracked_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    _TRACKED_CACHE = None


def is_tracked_steam_game(app_id: int | str | None) -> dict[str, Any] | None:
    """Return the tracked record if *app_id* is opted into iroh Steam sync."""
    if app_id is None:
        return None
    return load_tracked_steam_games().get(str(app_id))


def set_tracked_steam_game(
    app_id: str,
    tracked: bool,
    *,
    title: str = "",
    save_path: str = "",
    config: Any = None,
) -> dict[str, Any]:
    """Enable or disable iroh save syncing for a native Steam AppID."""
    key = str(app_id).strip()
    entries = load_tracked_steam_games()
    if not tracked:
        entries.pop(key, None)
        save_tracked_steam_games(entries)
        return {"app_id": key, "tracked": False}

    installed = find_installed_steam_game(key) or {}
    prev = entries.get(key, {})
    record = {
        "app_id": key,
        "title": title or installed.get("title") or prev.get("title") or f"Steam App {key}",
        "install_path": installed.get("install_path") or prev.get("install_path") or "",
        "compatdata_path": installed.get("compatdata_path") or prev.get("compatdata_path") or "",
        "save_path": save_path.strip() if save_path else str(prev.get("save_path") or ""),
    }
    entries[key] = record
    save_tracked_steam_games(entries)
    if save_path.strip() and config is not None:
        with contextlib.suppress(Exception):
            config.set(f"games.{key}.save_path", save_path.strip())
    return {**record, "tracked": True}
