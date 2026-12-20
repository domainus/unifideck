"""Shift-left integrity tests for vendored packages in ``py_modules/``.

Guards against partial vendoring (e.g. ``git commit -a`` skipping newly added
files under a ``.gitignore``d ``py_modules/*`` tree, which previously dropped
``websockets/proxy.py`` and broke every CDP WebSocket call in production).
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PY_MODULES = REPO_ROOT / "py_modules"

# Optional C speedups have pure-Python fallbacks guarded by ``try: ... except ImportError``.
_OPTIONAL_C_EXTENSIONS = frozenset({"speedups"})


def _missing_relative_imports(pkg_dir: Path) -> list[tuple[str, str]]:
    """Return ``(rel_file, import_spec)`` for broken relative imports in *pkg_dir*."""
    missing: list[tuple[str, str]] = []
    for pyfile in sorted(pkg_dir.rglob("*.py")):
        tree = ast.parse(pyfile.read_text(encoding="utf-8", errors="ignore"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.ImportFrom) and node.level > 0 and node.module):
                continue
            parts = node.module.split(".")
            if parts[-1] in _OPTIONAL_C_EXTENSIONS:
                continue
            base = pyfile.parent
            for _ in range(node.level - 1):
                base = base.parent
            target_py = base.joinpath(*parts).with_suffix(".py")
            target_pkg = base.joinpath(*parts, "__init__.py")
            parent_dir = base.joinpath(*parts[:-1])
            target_so = list(parent_dir.glob(f"{parts[-1]}.*.so")) if parent_dir.is_dir() else []
            if not (target_py.exists() or target_pkg.exists() or target_so):
                missing.append(
                    (str(pyfile.relative_to(PY_MODULES)), f"from {'.' * node.level}{node.module}"),
                )
    return missing


def test_vendored_packages_have_no_missing_relative_imports() -> None:
    """Every vendored third-party package in ``py_modules/`` must be self-consistent."""
    broken: list[tuple[str, str]] = []
    for entry in sorted(PY_MODULES.iterdir()):
        if (
            not entry.is_dir()
            or entry.name in ("unifideck", "pip", "__pycache__", "_vendor")
            or entry.name.endswith(".dist-info")
        ):
            continue
        broken.extend(_missing_relative_imports(entry))
    assert broken == [], f"Broken relative imports in vendored py_modules/: {broken}"


def test_vendored_websockets_imports_cleanly_ahead_of_site_packages() -> None:
    """``py_modules/websockets`` must resolve ``websockets.connect`` without site-packages."""
    code = (
        "import sys, pathlib;"
        f"py_mods = str(pathlib.Path({str(PY_MODULES)!r}).resolve());"
        "sys.path.insert(0, py_mods);"
        "import websockets, websockets.proxy, websockets.cli,"
        " websockets.asyncio.client, websockets.sync.client,"
        " websockets.asyncio.router, websockets.sync.router;"
        "assert pathlib.Path(websockets.__file__).resolve().is_relative_to(pathlib.Path(py_mods));"
        "assert callable(websockets.connect);"
    )
    proc = subprocess.run(
        [sys.executable, "-S", "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, (
        f"Vendored py_modules/websockets failed isolated import:\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )


@pytest.mark.asyncio
async def test_cdp_navigate_and_dlsite_cookie_capture_over_real_websocket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end loopback WebSocket check for ``navigate_tab`` + ``browser_content``."""
    import websockets

    from unifideck.auth.browser_content import cdp_eval_inner_text, cdp_get_cookies
    from unifideck.auth.edge_browser.cdp_client import EdgeCDPClient

    seen_methods: list[str] = []

    async def _cdp_handler(ws: Any) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            req_id = msg["id"]
            method = msg["method"]
            seen_methods.append(method)
            if method == "Page.enable":
                await ws.send(json.dumps({"id": req_id, "result": {}}))
            elif method == "Page.navigate":
                await ws.send(json.dumps({"id": req_id, "result": {"frameId": "f1"}}))
                await ws.send(json.dumps({"method": "Page.loadEventFired", "params": {}}))
            elif method == "Runtime.evaluate":
                await ws.send(
                    json.dumps(
                        {
                            "id": req_id,
                            "result": {"result": {"value": "authorized:99999"}},
                        },
                    ),
                )
            elif method == "Network.getCookies":
                await ws.send(
                    json.dumps(
                        {
                            "id": req_id,
                            "result": {
                                "cookies": [
                                    {
                                        "name": "__DLsite_SID",
                                        "value": "sess",
                                        "domain": ".dlsite.com",
                                        "path": "/",
                                        "httpOnly": True,
                                    },
                                ],
                            },
                        },
                    ),
                )

    async with websockets.serve(_cdp_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{port}/devtools/page/1"

        client = EdgeCDPClient(cdp_port=9222)
        monkeypatch.setattr(
            client,
            "list_targets",
            lambda: [{"type": "page", "webSocketDebuggerUrl": ws_url}],
        )
        ok = await client.navigate_tab("https://play.dlsite.com/", timeout=5.0)
        assert ok is True

        val = await cdp_eval_inner_text(
            ws_url, "play.dlsite.com", first_attempt=True, await_promise=True,
        )
        assert val == "authorized:99999"

        cookies_json = await cdp_get_cookies(
            ws_url,
            ("https://www.dlsite.com/", "https://play.dlsite.com/"),
            "play.dlsite.com",
            first_attempt=True,
        )
        assert cookies_json is not None
        parsed = json.loads(cookies_json)
        assert parsed[0]["name"] == "__DLsite_SID"
        assert "Page.navigate" in seen_methods
        assert "Runtime.evaluate" in seen_methods
        assert "Network.getCookies" in seen_methods
