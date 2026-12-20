"""Local daemon lifecycle and Unix-socket HTTP client for ``unifideck-iroh``."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[IrohClient]"
_VALID_SCOPES = frozenset({"all", "fallback"})
_HEALTH_WAIT_ATTEMPTS = 25
_HEALTH_WAIT_INTERVAL_S = 0.2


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


def _default_device_id() -> str:
    return socket.gethostname() or "unifideck"


_SETTINGS_CACHE: tuple[tuple[str, int, int], dict[str, Any]] | None = None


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
    """Read persisted iroh sync settings (works both in plugin and launcher).

    Precedence (lowest → highest):
      1. Hardcoded fallback defaults.
      2. ``config`` (``defaults/config.json`` + user overrides) as fallback when
         ``settings.json`` has not recorded a value yet.
      3. ``$XDG_DATA_HOME/unifideck/iroh/settings.json`` (mtime-cached).
      4. ``$XDG_DATA_HOME/unifideck/iroh/pair_state.json`` recovery.
    """
    defaults: dict[str, Any] = {
        "enabled": False,
        "scope": "all",
        "paired": False,
        "doc_id": "",
        "device_id": _default_device_id(),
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
    ])
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("unifideck-iroh")
    return Path(found) if found else None


class IrohClient:
    """Async Unix-socket client & daemon manager for ``unifideck-iroh``."""

    def __init__(
        self,
        *,
        config: Any = None,
        plugin_dir: str | None = None,
    ) -> None:
        self._config = config
        self._plugin_dir = plugin_dir
        self._proc: subprocess.Popen[bytes] | None = None
        self._start_lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None
        self._session_key: tuple[str, int] | None = None

    async def _get_session(self, sock: Path) -> aiohttp.ClientSession:
        loop_id = id(asyncio.get_running_loop())
        key = (str(sock), loop_id)
        if (
            self._session is not None
            and not self._session.closed
            and self._session_key == key
        ):
            return self._session
        await self._close_session()
        connector = aiohttp.UnixConnector(path=str(sock))
        self._session = aiohttp.ClientSession(connector=connector)
        self._session_key = key
        return self._session

    async def _close_session(self) -> None:
        sess = self._session
        self._session = None
        self._session_key = None
        if sess is not None and not sess.closed:
            with contextlib.suppress(Exception):
                await sess.close()

    def settings(self) -> dict[str, Any]:
        return load_iroh_settings(self._config)

    def is_enabled(self) -> bool:
        return bool(self.settings().get("enabled"))

    def is_active(self) -> bool:
        st = self.settings()
        return bool(st.get("enabled") and st.get("paired"))

    def scope(self) -> str:
        val = str(self.settings().get("scope") or "all")
        return val if val in _VALID_SCOPES else "all"

    def binary_path(self) -> Path | None:
        return find_iroh_binary(self._plugin_dir)

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        sock = iroh_socket_path()
        if not sock.exists():
            raise ConnectionError(f"iroh daemon socket missing: {sock}")
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        url = f"http://localhost{endpoint}"
        sess = await self._get_session(sock)
        try:
            async with sess.request(method, url, json=json_body, timeout=timeout) as resp:
                payload: Any = await resp.json(content_type=None)
                if resp.status >= 400:
                    err = (
                        payload.get("error")
                        if isinstance(payload, dict)
                        else f"HTTP {resp.status}"
                    )
                    raise RuntimeError(str(err))
                if not isinstance(payload, dict):
                    raise TypeError("Unexpected response from unifideck-iroh")
                return payload
        except (aiohttp.ClientError, OSError):
            await self._close_session()
            raise

    async def is_daemon_healthy(self) -> bool:
        try:
            res = await self._request("GET", "/health", timeout_s=2.0)
            return bool(res.get("ok"))
        except Exception:
            return False

    async def ensure_daemon(self) -> bool:
        """Start ``unifideck-iroh daemon`` if not already listening."""
        if await self.is_daemon_healthy():
            return True
        async with self._start_lock:
            if await self.is_daemon_healthy():
                return True
            binary = self.binary_path()
            if binary is None:
                logger.warning("%s binary unifideck-iroh not found", _LOG_PREFIX)
                return False
            data_dir = iroh_data_dir()
            sock = iroh_socket_path()
            await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)
            log_path = data_dir / "daemon.log"
            self._spawn_daemon(binary, data_dir, sock, log_path)
            for _ in range(_HEALTH_WAIT_ATTEMPTS):
                await asyncio.sleep(_HEALTH_WAIT_INTERVAL_S)
                if await self.is_daemon_healthy():
                    return True
            logger.warning("%s daemon failed to become healthy on %s", _LOG_PREFIX, sock)
            return False

    def _spawn_daemon(
        self, binary: Path, data_dir: Path, sock: Path, log_path: Path,
    ) -> None:
        cmd = [
            str(binary),
            "daemon",
            "--data-dir", str(data_dir),
            "--socket", str(sock),
        ]
        log_fh = log_path.open("ab")
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=log_fh,
                stderr=log_fh,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            logger.info("%s spawned unifideck-iroh daemon pid=%s", _LOG_PREFIX, self._proc.pid)
        finally:
            log_fh.close()

    async def stop_daemon(self) -> None:
        """Stop the daemon subprocess if this process spawned it."""
        await self._close_session()
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.terminate()
            await asyncio.to_thread(proc.wait, 3.0)
        if proc.poll() is None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.kill()
                await asyncio.to_thread(proc.wait, 2.0)

    async def _fetch_live_status(self, *, enabled: bool) -> dict[str, Any] | None:
        try:
            return await self._request("GET", "/status", timeout_s=5.0)
        except Exception:
            if not enabled or not await self.ensure_daemon():
                return None
        try:
            return await self._request("GET", "/status", timeout_s=5.0)
        except Exception as exc:
            logger.debug("%s status probe failed: %s", _LOG_PREFIX, exc)
            return None

    def _sync_live_status_settings(
        self, st: dict[str, Any], out: dict[str, Any],
    ) -> None:
        if (
            bool(st.get("paired")) == out["paired"]
            and str(st.get("doc_id") or "") == out["doc_id"]
        ):
            return
        updates: dict[str, Any] = {
            "paired": out["paired"],
            "doc_id": out["doc_id"],
        }
        if out["paired"] and not bool(st.get("paired")):
            updates["enabled"] = True
            out["enabled"] = True
        save_iroh_settings(updates, self._config)

    async def status(self) -> dict[str, Any]:
        st = self.settings()
        binary = self.binary_path()
        out: dict[str, Any] = {
            "available": binary is not None,
            "enabled": bool(st.get("enabled")),
            "scope": self.scope(),
            "running": False,
            "paired": bool(st.get("paired")),
            "doc_id": str(st.get("doc_id") or ""),
            "ticket": "",
            "node_id": "",
            "peers_connected": 0,
            "peer_ids": [],
            "saved_games_count": 0,
        }
        if not out["available"]:
            return out
        live = await self._fetch_live_status(enabled=bool(out["enabled"]))
        if live is not None:
            out.update({
                "running": True,
                "paired": bool(live.get("paired")),
                "doc_id": str(live.get("doc_id") or ""),
                "ticket": str(live.get("ticket") or ""),
                "node_id": str(live.get("node_id") or ""),
                "peers_connected": int(live.get("peers_connected") or 0),
                "peer_ids": list(live.get("peer_ids") or []),
                "saved_games_count": int(live.get("saved_games_count") or 0),
            })
            self._sync_live_status_settings(st, out)
        return out

    async def set_config(
        self,
        *,
        enabled: bool | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if enabled is not None:
            updates["enabled"] = bool(enabled)
        if scope is not None and scope in _VALID_SCOPES:
            updates["scope"] = scope
        if updates:
            save_iroh_settings(updates, self._config)
        if enabled is True:
            await self.ensure_daemon()
        elif enabled is False:
            await self.stop_daemon()
        return await self.status()

    async def create_pairing(self) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request("POST", "/pair/create", timeout_s=20.0)
        save_iroh_settings(
            {"enabled": True, "paired": True, "doc_id": str(res.get("doc_id") or "")},
            self._config,
        )
        return res

    async def join_pairing(self, ticket: str) -> dict[str, Any]:
        cleaned = ticket.strip()
        if not cleaned:
            raise ValueError("Pairing ticket cannot be empty")
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request(
            "POST", "/pair/join", json_body={"ticket": cleaned}, timeout_s=25.0,
        )
        save_iroh_settings(
            {"enabled": True, "paired": True, "doc_id": str(res.get("doc_id") or "")},
            self._config,
        )
        return res

    async def leave_pairing(self) -> dict[str, Any]:
        if await self.is_daemon_healthy():
            await self._request("POST", "/pair/leave", timeout_s=10.0)
        save_iroh_settings({"paired": False, "doc_id": ""}, self._config)
        return await self.status()

    async def discover_peers(self) -> list[dict[str, Any]]:
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request("GET", "/pair/discover", timeout_s=10.0)
        peers = res.get("peers")
        return list(peers) if isinstance(peers, list) else []

    async def open_pin_pairing(self) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request("POST", "/pair/pin/open", timeout_s=10.0)
        session = res.get("session")
        return dict(session) if isinstance(session, dict) else res

    async def join_by_pin(
        self, host: str, port: int, pin: str,
    ) -> dict[str, Any]:
        cleaned_host = host.strip()
        cleaned_pin = "".join(ch for ch in pin if ch.isdigit())
        if not cleaned_host or len(cleaned_pin) != 6:
            raise ValueError("Host and 6-digit PIN are required")
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request(
            "POST",
            "/pair/join-pin",
            json_body={"host": cleaned_host, "port": int(port), "pin": cleaned_pin},
            timeout_s=25.0,
        )
        save_iroh_settings(
            {"enabled": True, "paired": True, "doc_id": str(res.get("doc_id") or "")},
            self._config,
        )
        return res

    async def open_web_pairing(self) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise RuntimeError("unifideck-iroh daemon is not available")
        res = await self._request("POST", "/pair/web/open", timeout_s=10.0)
        web = res.get("web")
        return dict(web) if isinstance(web, dict) else res

    async def get_save_info(self, store: str, game_id: str) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        return await self._request(
            "GET", f"/saves/{store}/{game_id}", timeout_s=15.0,
        )

    async def push_save(
        self,
        store: str,
        game_id: str,
        local_dir: str,
        *,
        include_globs: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        device_id = str(self.settings().get("device_id") or _default_device_id())
        return await self._request(
            "POST",
            f"/saves/{store}/{game_id}/push",
            json_body={
                "local_dir": local_dir,
                "device_id": device_id,
                "include_globs": list(include_globs),
            },
            timeout_s=120.0,
        )

    async def pull_save(
        self, store: str, game_id: str, local_dir: str,
    ) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        return await self._request(
            "POST",
            f"/saves/{store}/{game_id}/pull",
            json_body={"local_dir": local_dir},
            timeout_s=120.0,
        )
