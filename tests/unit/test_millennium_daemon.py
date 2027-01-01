"""Unit tests for the Millennium localhost Python RPC daemon."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import aiohttp
import pytest

import millennium.daemon as daemon
from millennium.daemon import (
    UnifideckDaemonServer,
    _discover_rpc_methods,
    _list_directory_entries,
)


class _FakePlugin:
    """Minimal stand-in for main.Plugin with wrapped Decky RPC envelopes."""

    async def ping(self, value: str) -> dict[str, Any]:
        return {"success": True, "error": None, "data": {"echo": value}}

    async def add(self, a: int, b: int) -> dict[str, Any]:
        return {"success": True, "error": None, "data": a + b}

    async def boom(self) -> dict[str, Any]:
        raise RuntimeError("boom")

    async def _private(self) -> dict[str, Any]:
        return {"success": True, "error": None, "data": "secret"}

    def sync_helper(self) -> str:
        return "not-an-rpc"


def test_discover_rpc_methods_skips_private_and_sync() -> None:
    methods = _discover_rpc_methods(_FakePlugin())
    assert set(methods.keys()) == {"ping", "add", "boom"}


def test_list_directory_entries_filters_extensions_and_hidden(tmp_path: Path) -> None:
    (tmp_path / "Game.exe").write_text("bin")
    (tmp_path / "readme.txt").write_text("doc")
    (tmp_path / ".hidden.exe").write_text("hidden")
    (tmp_path / "subdir").mkdir()

    res = _list_directory_entries(
        {
            "path": str(tmp_path),
            "include_files": True,
            "include_folders": True,
            "extensions": ["exe"],
            "show_hidden": False,
        },
    )
    names = [e["name"] for e in res["entries"]]
    assert names == ["subdir", "Game.exe"]

    res_all = _list_directory_entries(
        {
            "path": str(tmp_path),
            "include_files": True,
            "include_folders": True,
            "extensions": [],
            "show_hidden": True,
        },
    )
    all_names = [e["name"] for e in res_all["entries"]]
    assert all_names == ["subdir", ".hidden.exe", "Game.exe", "readme.txt"]


@pytest.mark.asyncio
async def test_daemon_server_rpc_auth_cors_and_cleanup(tmp_path: Path) -> None:
    plugin = _FakePlugin()
    server = UnifideckDaemonServer(
        plugin,
        runtime_dir=tmp_path,
        host="127.0.0.1",
        port=0,
        version="0.8.1",
    )
    port = await server.start()
    try:
        info_path = tmp_path / "daemon.json"
        assert info_path.exists()
        mode = stat.S_IMODE(os.stat(info_path).st_mode)
        assert mode == 0o600

        info = json.loads(info_path.read_text(encoding="utf-8"))
        assert info["port"] == port
        assert info["url"] == f"http://127.0.0.1:{port}"
        token = info["token"]

        async with aiohttp.ClientSession() as session:
            # Health endpoint works without auth
            async with session.get(f"{info['url']}/health") as resp:
                assert resp.status == 200
                health = await resp.json()
                assert health["ok"] is True
                assert health["methods"] == (4 if daemon.sys.platform == "darwin" else 3)

            # Missing token rejected
            async with session.post(
                f"{info['url']}/rpc",
                json={"method": "ping", "args": ["hi"]},
            ) as resp:
                assert resp.status == 401

            # Authorized RPC call with Steam origin gets CORS + result
            headers = {
                "X-Unifideck-Token": token,
                "Origin": "https://steamloopback.host",
            }
            async with session.post(
                f"{info['url']}/rpc",
                headers=headers,
                json={"method": "add", "args": [20, 22]},
            ) as resp:
                assert resp.status == 200
                assert (
                    resp.headers.get("Access-Control-Allow-Origin")
                    == "https://steamloopback.host"
                )
                assert resp.headers.get("Access-Control-Max-Age") == "86400"
                payload = await resp.json()
                assert payload == {"success": True, "error": None, "data": 42}

            # Private methods cannot be called
            async with session.post(
                f"{info['url']}/rpc",
                headers=headers,
                json={"method": "_private", "args": []},
            ) as resp:
                assert resp.status == 400

            # Unknown method returns 404
            async with session.post(
                f"{info['url']}/rpc",
                headers=headers,
                json={"method": "nonexistent", "args": []},
            ) as resp:
                assert resp.status == 404

            # File listing endpoint works with auth
            (tmp_path / "sample.exe").write_text("x")
            async with session.post(
                f"{info['url']}/fs/list",
                headers=headers,
                json={"path": str(tmp_path), "extensions": ["exe"]},
            ) as resp:
                assert resp.status == 200
                fs_data = await resp.json()
                assert any(e["name"] == "sample.exe" for e in fs_data["entries"])

            # /auth/launch rejects unauthenticated requests
            async with session.post(
                f"{info['url']}/auth/launch",
                json={"store": "dlsite", "action": "auth"},
            ) as resp:
                assert resp.status == 401

            # /auth/launch rejects missing store
            async with session.post(
                f"{info['url']}/auth/launch",
                headers=headers,
                json={"action": "auth"},
            ) as resp:
                assert resp.status == 400
    finally:
        await server.stop()

    assert not (tmp_path / "daemon.json").exists()


def test_launch_desktop_auth_browser_uses_shared_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct Desktop browser launch reads the URL file and spawns auth/storefront."""
    monkeypatch.setattr("unifideck.auth.edge_browser.mac_store.default_app", lambda: None)
    launched: list[tuple[str, str]] = []

    class _FakeBrowser:
        is_installed = True

        def launch_auth(self, url: str) -> bool:
            launched.append(("auth", url))
            return True

        def launch_storefront(self, url: str) -> bool:
            launched.append(("storefront", url))
            return True

    class _FakeMs:
        _edge = _FakeBrowser()

    class _FakeRegistry:
        def get(self, name: str) -> object | None:
            return _FakeMs() if name == "microsoft" else None

    class _Plugin:
        registry = _FakeRegistry()

    monkeypatch.setattr(
        daemon,
        "_read_desktop_launch_url",
        lambda store, action: f"https://example.test/{store}/{action}",
    )

    assert daemon._launch_desktop_auth_browser(_Plugin(), "dlsite", "auth") == {
        "success": True,
    }
    assert daemon._launch_desktop_auth_browser(_Plugin(), "gog", "storefront") == {
        "success": True,
    }
    assert launched == [
        ("auth", "https://example.test/dlsite/auth"),
        ("storefront", "https://example.test/gog/storefront"),
    ]

    _FakeBrowser.is_installed = False
    assert daemon._launch_desktop_auth_browser(_Plugin(), "dlsite", "auth") == {
        "success": False,
        "error": "edge_not_installed",
    }


def test_read_desktop_launch_url_storefront_fallback_and_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Storefront desktop launch uses ``storefront_url`` and honors one-time targets."""
    import unifideck.core.store_urls as store_urls

    override_file = tmp_path / "storefront_target_itch.url"
    monkeypatch.setattr(
        store_urls,
        "storefront_target_path",
        lambda store: tmp_path / f"storefront_target_{store}.url",
    )

    assert daemon._read_desktop_launch_url("dlsite", "storefront") == (
        "https://www.dlsite.com/home/"
    )
    assert daemon._read_desktop_launch_url("gog", "storefront") == (
        "https://www.gog.com/"
    )

    override_file.write_text("https://itch.io/my-purchases/bundles\n", encoding="utf-8")
    assert daemon._read_desktop_launch_url("itch", "storefront") == (
        "https://itch.io/my-purchases/bundles"
    )
    # One-time target is consumed; next call falls back to the landing URL.
    assert not override_file.exists()
    assert daemon._read_desktop_launch_url("itch", "storefront") == "https://itch.io/"

    with pytest.raises(ValueError, match="Storefront URL not found"):
        daemon._read_desktop_launch_url("unknown_store", "storefront")


def test_resolve_desktop_browser_handles_missing_microsoft_store() -> None:
    """``_resolve_desktop_browser`` never raises KeyError if microsoft is absent."""

    class _RaisingRegistry:
        def get(self, name: str) -> object:
            raise KeyError(name)

    class _NoneStoreRegistry:
        def get_store(self, _name: str) -> object | None:
            return None

    class _PluginRaising:
        registry = _RaisingRegistry()

    class _PluginNone:
        registry = _NoneStoreRegistry()

    assert daemon._resolve_desktop_browser(_PluginRaising()) is not None
    assert daemon._resolve_desktop_browser(_PluginNone()) is not None


@pytest.mark.parametrize("exited", [True, False])
def test_mac_restart_only_reopens_after_exit(monkeypatch: pytest.MonkeyPatch, exited: bool) -> None:
    from unittest.mock import MagicMock

    watcher = MagicMock()
    watcher.control.return_value = [object()] if exited else []
    launch = MagicMock()
    monkeypatch.setattr(daemon.subprocess, "run", launch)
    daemon._reopen_steam_after_exit(watcher)
    watcher.close.assert_called_once()
    if exited:
        launch.assert_called_once_with(["/usr/bin/open", "-a", "Steam"], check=False)
    else:
        launch.assert_not_called()


@pytest.mark.parametrize("store", ["dlsite", "itch", "gog", "epic", "amazon", "ea", "dmm"])
@pytest.mark.parametrize("ready", [True, False])
def test_mac_store_tries_default_before_chrome(monkeypatch, store, ready):
    from unittest.mock import MagicMock

    from unifideck.auth.edge_browser import mac_store

    browser = MagicMock(is_installed=True)
    launch = MagicMock(return_value=ready)
    url = "https://example.test/auth"
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    monkeypatch.setattr(daemon, "_read_desktop_launch_url", lambda *_: url)
    monkeypatch.setattr(daemon, "_resolve_desktop_browser", lambda _: browser)
    monkeypatch.setattr(mac_store, "launch_default", launch)
    assert daemon._launch_desktop_auth_browser(None, store, "auth") == {"success": True}
    launch.assert_called_once_with(browser, store, "auth", url)
    if ready:
        browser.launch_auth.assert_not_called()
    else:
        browser.launch_auth.assert_called_once_with(url)


@pytest.mark.parametrize("ready", [True, False])
def test_ardia_has_its_own_store_profile_and_detects_startup_failure(monkeypatch, tmp_path, ready):
    from unittest.mock import MagicMock

    from unifideck.auth.edge_browser import mac_store

    browser = MagicMock(cdp_port=9222)
    browser.process.poll.return_value = None if ready else 2
    browser.cdp_alive.side_effect = [False, True]
    spawn = MagicMock(return_value=True)
    monkeypatch.setattr(mac_store, "default_app", lambda: Path("/Applications/Ardia.app"))
    monkeypatch.setattr(mac_store, "browser_root", lambda: tmp_path)
    monkeypatch.setattr(mac_store, "_spawn_edge_process", spawn)
    assert mac_store.launch_default(browser, "gog", "auth", "https://example.test/") is ready
    args = spawn.call_args.args[1]
    assert args[args.index("--data-dir") + 1] == str(tmp_path / "stores/Ardia/gog")
    assert "--remote-debugging-port=9222" in args
    assert "--no-ipc" in args
    assert browser.kill.call_count == (1 if ready else 2)
