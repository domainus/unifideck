"""Regression tests ensuring Epic ``legendary auth`` never opens the system browser.

On Desktop Linux/macOS (Millennium), ``legendary auth`` calls Python's
``webbrowser.open(url)`` unless ``BROWSER`` is overridden and
``--disable-webview`` is passed — which opened a duplicate tab in the user's
default browser where Unifideck's CDP monitor cannot capture the auth code.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from unifideck.stores.epic.auth import EpicAuthFlow


class _FakeProc:
    returncode: int | None = 0

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)
        self.stdout = self

    async def readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""

    async def communicate(self) -> tuple[bytes, bytes]:
        return b"".join(self._lines), b""

    def terminate(self) -> None:
        self.returncode = 0

    async def wait(self) -> int:
        return 0


@pytest.mark.asyncio
async def test_epic_auth_suppresses_system_browser_for_probe_and_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def _fake_exec(*args: Any, **kwargs: Any) -> _FakeProc:
        calls.append((args, kwargs))
        return _FakeProc([
            b"Please open: https://legendary.gl/epiclogin\n",
        ])

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    flow = EpicAuthFlow(
        bus=MagicMock(),
        orchestrator=MagicMock(),
        cli_path="/fake/legendary",
    )

    assert await flow._is_already_authed() is False
    url = await flow._fetch_login_url()
    assert url == "https://legendary.gl/epiclogin"

    assert len(calls) == 2
    for args, kwargs in calls:
        assert args[:3] == ("/fake/legendary", "auth", "--disable-webview")
        assert kwargs["env"]["BROWSER"] == "true"
