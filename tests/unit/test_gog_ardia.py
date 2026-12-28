"""The default-profile path owns one tab and falls back only on failure."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.core.types import AuthResult, Events
from unifideck.stores.gog import ardia
from unifideck.stores.gog.auth import GOGBrowserAuth
from unifideck.stores.gog.tokens import ExchangeOutcome


@pytest.mark.parametrize("reply", ["sample", "", None])
async def test_ardia_exchange_fallback_and_cancel(monkeypatch, reply):
    config = MagicMock(auth_url="https://auth.gog.com/auth", client_id="example",
                       redirect_uri="https://embed.gog.com/on_login_success?origin=client")
    browser = MagicMock()
    orch = MagicMock(run_flow=AsyncMock(return_value=AuthResult(success=True)))
    bus = MagicMock(emit=AsyncMock())
    tokens = MagicMock(exchange_code=AsyncMock(return_value=ExchangeOutcome.OK))
    monkeypatch.setattr(ardia, "cli_path", lambda: "ardia")
    monkeypatch.setattr(ardia, "authorize", AsyncMock(return_value=reply))
    flow = GOGBrowserAuth(bus, orch, tokens, config, browser)
    result = await flow.start_auth()
    assert result.metadata == {"pending": True, "browser_managed": True}
    await flow._desktop_task
    if reply:
        tokens.exchange_code.assert_awaited_once_with(reply)
        bus.emit.assert_any_await(Events.STORE_AUTH_COMPLETE, store="gog")
    else:
        tokens.exchange_code.assert_not_awaited()
    if reply == "":
        orch.run_flow.assert_awaited_once()
        browser.launch_auth.assert_called_once()
    else:
        browser.launch_auth.assert_not_called()
    if reply is None:
        bus.emit.assert_any_await(Events.STORE_AUTH_FAILED, store="gog", error="cancelled")


async def test_untrusted_authorization_url_never_opens(monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(ardia.asyncio, "create_subprocess_exec", spawn)
    assert await ardia.authorize("ardia", "https://auth.gog.com.invalid/auth") == ""
    spawn.assert_not_called()
