#!/usr/bin/env python3
"""Localhost RPC daemon hosting Unifideck's Decky-compatible Plugin backend.

Millennium v3 runs plugin backends inside a sandboxed LuaJIT VM, while
Unifideck's stores, sync engine, launcher, and iroh save sync live in
``py_modules/unifideck``. This daemon instantiates the exact same
``main.Plugin`` class that Decky Loader uses and exposes its public async
RPC methods over a token-authenticated loopback HTTP server.

State file (mode 0600):
    ``<runtime_dir>/daemon.json`` containing ``{url, host, port, token, pid}``.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import inspect
import json
import logging
import os
import secrets
import select
import signal
import subprocess
import sys
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from aiohttp import web

DEFAULT_HOST = "127.0.0.1"
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024
ALLOWED_CORS_PREFIXES = (
    "https://steamloopback.host",
    "http://steamloopback.host",
    "https://store.steampowered.com",
    "https://steamcommunity.com",
    "http://127.0.0.1",
    "http://localhost",
)

logger = logging.getLogger("unifideck.daemon")


def resolve_plugin_dir(override: str | None = None) -> Path:
    """Resolve the Unifideck plugin root directory containing ``main.py``."""
    raw = override or os.environ.get("DECKY_PLUGIN_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def resolve_runtime_dir(override: str | None = None) -> Path:
    """Resolve the writable Unifideck runtime directory."""
    raw = override or os.environ.get("DECKY_PLUGIN_RUNTIME_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".local" / "share" / "unifideck").resolve()


def _configure_logging(runtime_dir: Path, verbose: bool = False) -> None:
    log_dir = runtime_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "daemon.log"

    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("[%(asctime)s][%(levelname)s][%(name)s]: %(message)s")

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    file_handler.setFormatter(fmt)

    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(stream_handler)


def _cors_origin(request: web.Request) -> str | None:
    origin = request.headers.get("Origin", "")
    if not origin:
        return None
    for prefix in ALLOWED_CORS_PREFIXES:
        if origin == prefix or origin.startswith(prefix + ":"):
            return origin
    return None


def _apply_cors(request: web.Request, response: web.StreamResponse) -> web.StreamResponse:
    origin = _cors_origin(request)
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, X-Unifideck-Token"
        )
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Max-Age"] = "86400"
    return response


def _list_directory_entries(payload: dict[str, Any]) -> dict[str, Any]:
    """List directory entries for the Millennium file-picker shim."""
    raw_path = str(payload.get("path") or Path.home())
    target = Path(raw_path).expanduser()
    if not target.exists():
        target = Path.home()
    if target.is_file():
        target = target.parent
    resolved = target.resolve()

    include_files = bool(payload.get("include_files", True))
    include_folders = bool(payload.get("include_folders", True))
    show_hidden = bool(payload.get("show_hidden", False))
    raw_exts = payload.get("extensions") or []
    exts = {
        f".{str(ext).lstrip('.').lower()}"
        for ext in raw_exts
        if isinstance(ext, str) and ext.strip()
    }

    entries: list[dict[str, Any]] = []
    try:
        children = sorted(
            resolved.iterdir(),
            key=lambda p: (not p.is_dir(), p.name.lower()),
        )
    except OSError as exc:
        return {"path": str(resolved), "parent": str(resolved.parent), "entries": [], "error": str(exc)}

    for child in children:
        if not show_hidden and child.name.startswith("."):
            continue
        try:
            is_dir = child.is_dir()
        except OSError:
            continue
        if is_dir and not include_folders:
            continue
        if not is_dir:
            if not include_files:
                continue
            if exts and child.suffix.lower() not in exts:
                continue
        entries.append(
            {
                "name": child.name,
                "path": str(child),
                "realpath": str(child.resolve()) if child.exists() else str(child),
                "is_dir": is_dir,
            },
        )

    return {
        "path": str(resolved),
        "parent": str(resolved.parent) if resolved.parent != resolved else None,
        "entries": entries,
    }


def _write_daemon_info(info_path: Path, data: dict[str, Any]) -> None:
    info_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = info_path.with_suffix(".json.tmp")
    encoded = json.dumps(data, indent=2) + "\n"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, info_path)


def _remove_daemon_info(info_path: Path, expected_pid: int) -> None:
    try:
        if not info_path.exists():
            return
        raw = json.loads(info_path.read_text(encoding="utf-8"))
        if raw.get("pid") == expected_pid:
            info_path.unlink(missing_ok=True)
    except Exception:
        logger.debug("Ignoring daemon.json cleanup error", exc_info=True)


def _discover_rpc_methods(plugin: Any) -> dict[str, Any]:
    methods: dict[str, Any] = {}
    for name in dir(plugin):
        if name.startswith("_"):
            continue
        attr = getattr(plugin, name, None)
        if inspect.iscoroutinefunction(attr):
            methods[name] = attr
    return methods


def _resolve_desktop_browser(plugin: Any) -> Any:
    """Return the shared EdgeBrowser singleton if wired, else a fresh instance."""
    registry = getattr(plugin, "registry", None)
    ms_store: Any = None
    if registry is not None:
        get_store = getattr(registry, "get_store", None)
        if callable(get_store):
            ms_store = get_store("microsoft")
        else:
            try:
                ms_store = registry.get("microsoft")
            except KeyError:
                ms_store = None
    browser = getattr(ms_store, "_edge", None)
    if browser is not None:
        return browser
    from unifideck.auth.edge_browser import EdgeBrowser

    return EdgeBrowser()


def _read_desktop_launch_url(store: str, action: str) -> str:
    """Read the persisted OAuth or storefront URL written for ``store``."""
    if action == "storefront":
        from unifideck.core.store_urls import storefront_url, take_storefront_target

        url = take_storefront_target(store) or storefront_url(store)
        if not url:
            raise ValueError(f"Storefront URL not found for {store}")
        return url
    from unifideck.launcher.flows.auth import read_auth_url

    return read_auth_url(store)


def _launch_desktop_auth_browser(
    plugin: Any, store: str, action: str,
) -> dict[str, Any]:
    """Use the Mac default browser when it supports UniFiDeck's sign-in monitor."""
    try:
        url = _read_desktop_launch_url(store, action)
    except Exception as exc:
        logger.warning("[DesktopAuth:%s] failed to read %s URL: %s", store, action, exc)
        return {"success": False, "error": str(exc), "_status": 400}
    browser = _resolve_desktop_browser(plugin)
    if not getattr(browser, "is_installed", False):
        return {"success": False, "error": "edge_not_installed"}
    if sys.platform == "darwin" and store in {"dlsite", "itch", "gog", "epic", "amazon", "ea", "dmm"}:
        from unifideck.auth.edge_browser.mac_store import launch_default

        if launch_default(browser, store, action, url):
            return {"success": True}
    launcher = (
        browser.launch_storefront if action == "storefront" else browser.launch_auth
    )
    started = bool(launcher(url))
    if not started:
        return {"success": False, "error": "edge_auth_launch_failed"}
    logger.info("[DesktopAuth:%s] launched %s browser window directly", store, action)
    return {"success": True}


def _reopen_steam_after_exit(watcher: select.kqueue) -> None:
    """Bound the wait so cancelling a restart cannot affect a later normal quit."""
    with closing(watcher):
        if not watcher.control(None, 1, 60):
            logger.info("Steam restart expired without an exit")
            return
    # Launch Services reuses an existing instance if Steam already relaunched.
    result = subprocess.run(["/usr/bin/open", "-a", "Steam"], check=False)
    logger.info("Steam relaunch requested (status %d)", result.returncode)


class UnifideckDaemonServer:
    """Loopback aiohttp server wrapping a ``main.Plugin`` instance."""

    def __init__(
        self,
        plugin: Any,
        *,
        runtime_dir: Path,
        host: str = DEFAULT_HOST,
        port: int = 0,
        token: str | None = None,
        version: str = "0.0.0",
    ) -> None:
        self.plugin = plugin
        self.runtime_dir = runtime_dir
        self.host = host
        self.port = port
        self.token = token or secrets.token_hex(32)
        self.version = version
        os.environ.setdefault("UNIFIDECK_RUNTIME", "millennium")
        self.methods = _discover_rpc_methods(plugin)
        self._restart_waiter: asyncio.Task[None] | None = None
        if sys.platform == "darwin":
            self.methods["prepare_steam_restart"] = self._prepare_steam_restart
        self.info_path = runtime_dir / "daemon.json"
        self.bound_port: int | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._app = self._build_app()

    def _check_auth(self, request: web.Request) -> bool:
        supplied = request.headers.get("X-Unifideck-Token", "")
        return bool(supplied) and hmac.compare_digest(supplied, self.token)

    def _build_app(self) -> web.Application:
        @web.middleware
        async def cors_middleware(
            request: web.Request,
            handler: Any,
        ) -> web.StreamResponse:
            if request.method == "OPTIONS":
                return _apply_cors(request, web.Response(status=204))
            try:
                response = await handler(request)
            except web.HTTPException as exc:
                return _apply_cors(request, exc)
            return _apply_cors(request, response)

        app = web.Application(
            client_max_size=MAX_REQUEST_BODY_BYTES,
            middlewares=[cors_middleware],
        )
        app.router.add_get("/health", self._handle_health)
        app.router.add_post("/rpc", self._handle_rpc)
        app.router.add_post("/fs/list", self._handle_fs_list)
        app.router.add_post("/auth/launch", self._handle_auth_launch)
        return app

    async def _prepare_steam_restart(self) -> dict[str, bool]:
        """Register for the running client's exit before the UI requests shutdown."""
        if self._restart_waiter and not self._restart_waiter.done():
            return {"success": True}
        pid = int((await asyncio.to_thread(
            subprocess.check_output,
            ["/usr/bin/pgrep", "-x", "-u", str(os.getuid()), "steam_osx"],
        )).strip())
        # Another request can register the watcher while pgrep runs.
        if self._restart_waiter and not self._restart_waiter.done():
            return {"success": True}
        watcher = select.kqueue()
        try:
            event = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                  flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                  fflags=select.KQ_NOTE_EXIT)
            watcher.control([event], 0, 0)
        except Exception:
            watcher.close()
            raise
        self._restart_waiter = asyncio.create_task(
            asyncio.to_thread(_reopen_steam_after_exit, watcher),
        )
        logger.info("Watching Steam PID %d for requested restart", pid)
        return {"success": True}

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "ready": True,
                "pid": os.getpid(),
                "version": self.version,
                "methods": len(self.methods),
            },
        )

    async def _handle_rpc(self, request: web.Request) -> web.Response:
        if not self._check_auth(request):
            return web.json_response(
                {"success": False, "error": "Unauthorized", "data": None},
                status=401,
            )

        try:
            body = await request.json()
        except Exception as exc:
            return web.json_response(
                {"success": False, "error": f"Invalid JSON: {exc}", "data": None},
                status=400,
            )

        if not isinstance(body, dict):
            return web.json_response(
                {"success": False, "error": "Body must be a JSON object", "data": None},
                status=400,
            )

        method = body.get("method")
        args = body.get("args", [])
        if not isinstance(method, str) or not method or method.startswith("_"):
            return web.json_response(
                {"success": False, "error": "Invalid RPC method", "data": None},
                status=400,
            )
        if not isinstance(args, list):
            return web.json_response(
                {"success": False, "error": "RPC args must be a list", "data": None},
                status=400,
            )

        fn = self.methods.get(method)
        if fn is None:
            return web.json_response(
                {"success": False, "error": f"Unknown RPC method: {method}", "data": None},
                status=404,
            )

        try:
            result = await fn(*args)
            return web.json_response(result)
        except Exception as exc:
            logger.exception("RPC %s failed", method)
            return web.json_response(
                {"success": False, "error": str(exc), "data": None},
                status=500,
            )

    async def _handle_fs_list(self, request: web.Request) -> web.Response:
        if not self._check_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        listing = await asyncio.to_thread(_list_directory_entries, body)
        return web.json_response(listing)

    async def _handle_auth_launch(self, request: web.Request) -> web.Response:
        if not self._check_auth(request):
            return web.json_response(
                {"success": False, "error": "Unauthorized"}, status=401,
            )
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        store = str(body.get("store") or "").strip().lower()
        action = str(body.get("action") or "auth").strip().lower()
        if not store:
            return web.json_response(
                {"success": False, "error": "Missing store"}, status=400,
            )
        result = await asyncio.to_thread(
            _launch_desktop_auth_browser, self.plugin, store, action,
        )
        status = 200 if result.get("success") else int(result.pop("_status", 200))
        return web.json_response(result, status=status)

    async def start(self) -> int:
        """Bind the loopback HTTP server and publish ``daemon.json``."""
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()

        server = self._site._server
        assert server is not None and server.sockets
        sock_port = int(server.sockets[0].getsockname()[1])
        self.bound_port = sock_port

        _write_daemon_info(
            self.info_path,
            {
                "url": f"http://{self.host}:{sock_port}",
                "host": self.host,
                "port": sock_port,
                "token": self.token,
                "pid": os.getpid(),
                "version": self.version,
            },
        )
        logger.info(
            "Unifideck Millennium daemon listening on http://%s:%d (%d RPC methods)",
            self.host,
            sock_port,
            len(self.methods),
        )
        return sock_port

    async def stop(self) -> None:
        """Stop the HTTP server and remove ``daemon.json``."""
        _remove_daemon_info(self.info_path, os.getpid())
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None


def _read_plugin_version(plugin_dir: Path) -> str:
    plugin_json = plugin_dir / "plugin.json"
    try:
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
        return str(data.get("version") or "0.0.0")
    except Exception:
        return "0.0.0"


async def run_daemon(
    *,
    plugin_dir: Path,
    runtime_dir: Path,
    host: str = DEFAULT_HOST,
    port: int = 0,
    verbose: bool = False,
) -> None:
    """Boot ``main.Plugin``, serve loopback RPCs, and shut down cleanly on signal."""
    os.environ["UNIFIDECK_RUNTIME"] = "millennium"
    os.environ["DECKY_PLUGIN_DIR"] = str(plugin_dir)
    os.environ["DECKY_PLUGIN_RUNTIME_DIR"] = str(runtime_dir)

    _configure_logging(runtime_dir, verbose=verbose)
    logger.info(
        "Starting Unifideck daemon (plugin_dir=%s, runtime_dir=%s)",
        plugin_dir,
        runtime_dir,
    )

    sys.path.insert(0, str(plugin_dir))
    import main as unifideck_main

    plugin = unifideck_main.Plugin()
    await plugin._main()

    server = UnifideckDaemonServer(
        plugin,
        runtime_dir=runtime_dir,
        host=host,
        port=port,
        version=_read_plugin_version(plugin_dir),
    )
    await server.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await stop_event.wait()
    finally:
        logger.info("Shutting down Unifideck daemon...")
        await server.stop()
        try:
            await plugin._unload()
        except Exception:
            logger.exception("Error during plugin._unload()")
        logger.info("Unifideck daemon stopped.")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Run Unifideck's Python backend as a localhost RPC daemon for Millennium.",
    )
    parser.add_argument(
        "--plugin-dir",
        default=None,
        help="Path to the Unifideck root containing main.py and py_modules/",
    )
    parser.add_argument(
        "--runtime-dir",
        default=None,
        help="Writable runtime directory (default: ~/.local/share/unifideck)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("UNIFIDECK_DAEMON_HOST", DEFAULT_HOST),
        help="Bind host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("UNIFIDECK_DAEMON_PORT", "0")),
        help="Bind port (default: 0 for ephemeral)",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    plugin_dir = resolve_plugin_dir(args.plugin_dir)
    runtime_dir = resolve_runtime_dir(args.runtime_dir)

    asyncio.run(
        run_daemon(
            plugin_dir=plugin_dir,
            runtime_dir=runtime_dir,
            host=args.host,
            port=args.port,
            verbose=args.verbose,
        ),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
