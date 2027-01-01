"""DMM region-pass cookies for web, Game Player and the sign-in browser."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from yarl import URL

from unifideck.auth.edge_browser.cdp_client import EdgeCDPClient
from unifideck.stores.dmm.auth import (
    DOUJIN_LIBRARY_PAGE,
    DmmAuthFlow,
    dmm_browser_region_cookies,
)
from unifideck.stores.dmm.dgp_api import DmmDgpApiClient
from unifideck.stores.dmm.session import DmmSessionStore

REGION_COOKIES = {
    "ckcy_remedied_check": "ec_mrnhbtk",
    "ckcy": "1",
    "cklg": "ja",
}


def _cookies_for(jar: Any, url: str) -> dict[str, str]:
    return {name: morsel.value for name, morsel in jar.filter_cookies(URL(url)).items()}


def _assert_region_cookies(cookies: dict[str, str]) -> None:
    for name, value in REGION_COOKIES.items():
        assert cookies.get(name) == value


@pytest.mark.asyncio
async def test_web_cookie_jar_carries_region_flags_to_pages_proxy_and_cdn(
    tmp_path: Path,
) -> None:
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    jar = sessions.build_cookie_jar()
    for url in (
        "https://www.dmm.co.jp/dc/-/mylibrary/",
        "https://www.dmm.co.jp/dc/-/proxy/=/transfer_type=download/shop=doujin/product_id=d_1/",
        "https://dlsoft.dmm.co.jp/library/",
        "https://doujin03.contents.doujin.dmm.co.jp/bb/cggame/d_1.zip",
        "https://dlsoft.dmm.co.jp/download/",
    ):
        cookies = _cookies_for(jar, url)
        _assert_region_cookies(cookies)
        assert cookies["age_check_done"] == "1"


@pytest.mark.asyncio
async def test_dgp_session_sends_region_cookie_without_web_cookies(tmp_path: Path) -> None:
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    client = DmmDgpApiClient(sessions)
    async with client._make_session() as session:
        cookies = _cookies_for(
            session.cookie_jar,
            "https://apidgp-gameplayer.games.dmm.com/v5/userinfo",
        )
    _assert_region_cookies(cookies)
    assert "login_secure_id" not in cookies


@pytest.mark.asyncio
async def test_auth_seeds_region_cookies_before_library_navigation(tmp_path: Path) -> None:
    edge = MagicMock()
    edge.set_cookies = AsyncMock(return_value=True)
    edge.navigate_tab = AsyncMock(return_value=True)
    dgp = MagicMock()
    dgp.exchange_code = AsyncMock(return_value="dgp-token")
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    flow = DmmAuthFlow(
        bus=MagicMock(), orchestrator=MagicMock(), session_store=sessions,
        web_api=MagicMock(), dgp_api=dgp, edge=lambda: edge,
    )

    steered, captured = await flow._steer_once(
        edge,
        ["https://webdgp-gameplayer.games.dmm.com/login/success?code=demo"],
        0,
        False,
    )

    assert steered == 1 and captured is True
    edge.set_cookies.assert_awaited_once_with(dmm_browser_region_cookies())
    edge.navigate_tab.assert_awaited_once_with(DOUJIN_LIBRARY_PAGE)


@pytest.mark.asyncio
async def test_region_notice_retries_once_after_seeding_cookies(tmp_path: Path) -> None:
    region_page = [{
        "type": "page",
        "url": "https://special.fanza.jp/not-available-in-your-region/?source=login",
    }]
    edge = MagicMock()
    edge.set_cookies = AsyncMock(return_value=True)
    edge.navigate_tab = AsyncMock(return_value=True)
    edge.list_targets.return_value = region_page
    sessions = DmmSessionStore(str(tmp_path / "session.json"))
    flow = DmmAuthFlow(
        bus=MagicMock(), orchestrator=MagicMock(is_running=True), session_store=sessions,
        web_api=MagicMock(), dgp_api=MagicMock(), edge=lambda: edge,
    )
    flow._finish_without_web = AsyncMock()

    with patch("unifideck.stores.dmm.auth._STEER_POLL_S", 0):
        await asyncio.wait_for(flow._watch_pages(edge, dgp_captured=True), timeout=1)

    edge.set_cookies.assert_awaited_once_with(dmm_browser_region_cookies())
    edge.navigate_tab.assert_awaited_once_with(DOUJIN_LIBRARY_PAGE)
    flow._finish_without_web.assert_awaited_once_with(True, True)


@pytest.mark.asyncio
async def test_cdp_set_cookies_uses_network_set_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    import websockets

    seen: list[dict[str, Any]] = []

    async def handler(ws: Any) -> None:
        async for raw in ws:
            message = json.loads(raw)
            seen.append(message)
            await ws.send(json.dumps({
                "id": message["id"],
                "result": {"success": True},
            }))

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{port}/devtools/page/1"
        client = EdgeCDPClient(cdp_port=9222)
        monkeypatch.setattr(
            client,
            "list_targets",
            lambda: [{"type": "page", "webSocketDebuggerUrl": ws_url}],
        )
        ok = await client.set_cookies([{
            "name": "ckcy_remedied_check",
            "value": "ec_mrnhbtk",
            "domain": ".dmm.co.jp",
            "path": "/",
            "secure": True,
        }])

    assert ok is True
    assert seen == [{
        "id": 1,
        "method": "Network.setCookie",
        "params": {
            "name": "ckcy_remedied_check",
            "value": "ec_mrnhbtk",
            "domain": ".dmm.co.jp",
            "path": "/",
            "secure": True,
            "httpOnly": False,
        },
    }]
