"""Local daemon lifecycle and Unix-socket HTTP client for ``unifideck-iroh``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
from pathlib import Path
from typing import Any

import aiohttp

from .iroh_settings import (
    _VALID_SCOPES,
    default_device_id,
    find_iroh_binary,
    iroh_data_dir,
    iroh_socket_path,
    load_iroh_settings,
    save_iroh_settings,
)

logger = logging.getLogger(__name__)

_LOG_PREFIX = "[IrohClient]"
_HEALTH_WAIT_ATTEMPTS = 25
_HEALTH_WAIT_INTERVAL_S = 0.2
_default_device_id = default_device_id
# Shared per-(event-loop, socket-path) lock so concurrent ensure_daemon() calls
# across separate IrohClient instances (e.g. CloudSaveService + PlaytimeService)
# never race to spawn duplicate unifideck-iroh processes on startup.
_START_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _start_lock_for(sock: Path) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), str(sock))
    lock = _START_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _START_LOCKS[key] = lock
    return lock

__all__ = [
    "IrohClient",
    "find_iroh_binary",
    "iroh_data_dir",
    "iroh_socket_path",
    "load_iroh_settings",
    "save_iroh_settings",
]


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
            res = await self._request("GET", "/health", timeout_s=3.0)
            return bool(res.get("ok"))
        except Exception:
            return False

    async def ensure_daemon(self) -> bool:
        """Start ``unifideck-iroh daemon`` if not already listening."""
        if await self.is_daemon_healthy():
            return True
        sock = iroh_socket_path()
        async with _start_lock_for(sock):
            if await self.is_daemon_healthy():
                return True
            if self._proc is not None and self._proc.poll() is None:
                await asyncio.sleep(_HEALTH_WAIT_INTERVAL_S)
                if await self.is_daemon_healthy():
                    return True
                logger.warning(
                    "%s existing daemon pid=%s unresponsive; restarting",
                    _LOG_PREFIX, self._proc.pid,
                )
                await self.stop_daemon()
            binary = self.binary_path()
            if binary is None:
                logger.warning("%s binary unifideck-iroh not found", _LOG_PREFIX)
                return False
            data_dir = iroh_data_dir()
            await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)
            log_path = data_dir / "daemon.log"
            self._spawn_daemon(binary, data_dir, sock, log_path)
            for _ in range(_HEALTH_WAIT_ATTEMPTS):
                await asyncio.sleep(_HEALTH_WAIT_INTERVAL_S)
                if await self.is_daemon_healthy():
                    return True
            logger.warning("%s daemon failed to become healthy on %s", _LOG_PREFIX, sock)
            await self.stop_daemon()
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
            "metrics": None,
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
            if out["paired"]:
                out["metrics"] = await self._fetch_metrics_summary()
            self._sync_live_status_settings(st, out)
        return out

    async def _fetch_metrics_summary(self) -> dict[str, Any] | None:
        """Best-effort compact summary from ``/metrics`` for the settings panel."""
        try:
            raw = await self._request("GET", "/metrics", timeout_s=3.0)
        except Exception:
            return None
        raw_games = raw.get("games")
        games: list[Any] = raw_games if isinstance(raw_games, list) else []
        last_sync_ts = max(
            (float(g.get("updated_at") or 0.0) for g in games if isinstance(g, dict)),
            default=0.0,
        )
        devices = sorted({
            str(g.get("device_id") or "").strip()
            for g in games
            if isinstance(g, dict) and str(g.get("device_id") or "").strip()
        })
        return {
            "total_save_bytes": int(raw.get("total_save_bytes") or 0),
            "total_archive_bytes": int(raw.get("total_archive_bytes") or 0),
            "total_history_snapshots": int(raw.get("total_history_snapshots") or 0),
            "last_sync_ts": last_sync_ts,
            "devices": devices,
        }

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

    async def list_save_history(
        self, store: str, game_id: str,
    ) -> list[dict[str, Any]]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        res = await self._request(
            "GET", f"/saves/{store}/{game_id}/history", timeout_s=15.0,
        )
        versions = res.get("versions")
        return list(versions) if isinstance(versions, list) else []

    async def restore_save_version(
        self, store: str, game_id: str, local_dir: str, archive_hash: str,
    ) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        return await self._request(
            "POST",
            f"/saves/{store}/{game_id}/restore",
            json_body={"local_dir": local_dir, "archive_hash": archive_hash},
            timeout_s=120.0,
        )

    async def get_metrics(self) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        return await self._request("GET", "/metrics", timeout_s=10.0)

    async def run_gc(self) -> dict[str, Any]:
        if not await self.ensure_daemon():
            raise ConnectionError("unifideck-iroh daemon is not running")
        return await self._request("POST", "/gc", timeout_s=30.0)
