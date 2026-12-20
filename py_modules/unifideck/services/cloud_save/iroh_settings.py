"""Settings persistence and binary discovery for ``unifideck-iroh``."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
from pathlib import Path
from typing import Any

_VALID_SCOPES = frozenset({"all", "fallback"})
_SETTINGS_CACHE: tuple[tuple[str, int, int], dict[str, Any]] | None = None


def iroh_data_dir() -> Path:
    """Resolve ``$XDG_DATA_HOME/unifideck/iroh`` dynamically (pytest-safe)."""
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "unifideck" / "iroh"


def iroh_socket_path() -> Path:
    return iroh_data_dir() / "daemon.sock"


def _settings_path() -> Path:
    return iroh_data_dir() / "settings.json"


def _pair_state_path() -> Path:
    return iroh_data_dir() / "pair_state.json"


def default_device_id() -> str:
    return socket.gethostname() or "unifideck"


def _read_cached_settings_json(path: Path) -> dict[str, Any] | None:
    global _SETTINGS_CACHE
    try:
        st = path.stat()
    except OSError:
        _SETTINGS_CACHE = None
        return None
    cache_key = (str(path), st.st_mtime_ns, st.st_size)
    if _SETTINGS_CACHE is not None and _SETTINGS_CACHE[0] == cache_key:
        return _SETTINGS_CACHE[1]
    with contextlib.suppress(OSError, ValueError):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            _SETTINGS_CACHE = (cache_key, raw)
            return raw
    return None


def _recover_pair_state(
    defaults: dict[str, Any], *, has_settings_file: bool,
) -> None:
    if defaults.get("paired") and defaults.get("doc_id"):
        return
    pair_path = _pair_state_path()
    if not pair_path.is_file():
        return
    with contextlib.suppress(OSError, ValueError):
        pair_raw = json.loads(pair_path.read_text(encoding="utf-8"))
        doc_id = (
            str(pair_raw.get("doc_id") or "").strip()
            if isinstance(pair_raw, dict)
            else ""
        )
        if doc_id:
            defaults["paired"] = True
            defaults["doc_id"] = doc_id
            if not has_settings_file:
                defaults["enabled"] = True


def load_iroh_settings(config: Any = None) -> dict[str, Any]:
    """Read persisted iroh sync settings (works both in plugin and launcher)."""
    defaults: dict[str, Any] = {
        "enabled": False,
        "scope": "all",
        "paired": False,
        "doc_id": "",
        "device_id": default_device_id(),
    }
    if config is not None:
        cfg_enabled = config.get("cloud.iroh_enabled", None)
        if isinstance(cfg_enabled, bool):
            defaults["enabled"] = cfg_enabled
        cfg_scope = config.get("cloud.iroh_scope", None)
        if cfg_scope in _VALID_SCOPES:
            defaults["scope"] = cfg_scope
    raw = _read_cached_settings_json(_settings_path())
    if raw is not None:
        defaults.update(raw)
    _recover_pair_state(defaults, has_settings_file=raw is not None)
    if defaults.get("scope") not in _VALID_SCOPES:
        defaults["scope"] = "all"
    return defaults


def save_iroh_settings(data: dict[str, Any], config: Any = None) -> dict[str, Any]:
    """Persist iroh sync settings atomically (mode 0600) and mirror to config."""
    global _SETTINGS_CACHE
    merged = load_iroh_settings(config)
    merged.update(data)
    if merged.get("scope") not in _VALID_SCOPES:
        merged["scope"] = "all"
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        tmp.chmod(0o600)
    tmp.replace(path)
    _SETTINGS_CACHE = None
    if config is not None:
        with contextlib.suppress(Exception):
            config.set("cloud.iroh_enabled", bool(merged["enabled"]))
            config.set("cloud.iroh_scope", str(merged["scope"]))
    return merged


def find_iroh_binary(plugin_dir: str | None = None) -> Path | None:
    """Locate the ``unifideck-iroh`` executable on disk."""
    env_bin = os.environ.get("UNIFIDECK_IROH_BIN")
    candidates: list[Path] = []
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    if plugin_dir:
        candidates.append(Path(plugin_dir) / "bin" / "unifideck-iroh")
    pkg_root = Path(__file__).resolve().parents[4]
    candidates.extend([
        pkg_root / "bin" / "unifideck-iroh",
        Path.home() / "homebrew" / "plugins" / "Unifideck" / "bin" / "unifideck-iroh",
        Path.home() / ".local" / "share" / "unifideck" / "bin" / "unifideck-iroh",
        Path.home() / ".local" / "share" / "unifideck" / "app" / "bin" / "unifideck-iroh",
    ])
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("unifideck-iroh")
    return Path(found) if found else None
