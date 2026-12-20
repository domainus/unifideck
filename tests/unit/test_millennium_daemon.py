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
                assert health["methods"] == 3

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
