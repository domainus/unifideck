"""Regression tests for GOG pre-download token validation.

``gogdl`` calls ``dl_utils.get_secure_link`` with ``logger=None`` and
infinitely recurses every 0.2s on HTTP 401 with zero log output, leaking
hundreds of sockets until the 120s stall watchdog kills the download.

That happened whenever ``gog_token.json`` had a fresh file mtime (e.g.
copied/re-encrypted across devices, restored from backup, or revoked early
on GOG's servers) while carrying an expired ``access_token``, compounded by
``_GogdlCreds`` stamping ``loginTime = time.time()`` so ``gogdl`` also
believed the token was brand new.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from unifideck.stores.gog.config import GOGConfig
from unifideck.stores.gog.tokens.gogdl_credentials import _GogdlCreds
from unifideck.stores.gog.tokens.manager import GOGTokenManager
from unifideck.stores.gog.tokens.oauth import _TokenOAuth

_STALE_VALUE = "stale-value"
_FRESH_VALUE = "fresh-value"
_REFRESH_VALUE = "refresh-value"


def _make_manager(
    *,
    access: str = _STALE_VALUE,
    refresh: str = _REFRESH_VALUE,
    obtained_at: float | None = None,
) -> GOGTokenManager:
    manager = GOGTokenManager.__new__(GOGTokenManager)
    manager._config = GOGConfig(
        client_id="46899977096215655",
        token_refresh_threshold_seconds=2400,
    )
    manager._refresh_lock = asyncio.Lock()
    manager._access_token = access
    manager._refresh_token = refresh
    manager._obtained_at = obtained_at if obtained_at is not None else time.time()
    manager._gogdl = _GogdlCreds(config=manager._config)
    return manager


@pytest.mark.asyncio
async def test_ensure_valid_forces_refresh_on_401_despite_fresh_mtime() -> None:
    """A token that looks young by age but gets 401 from content-system must force-refresh."""
    manager = _make_manager(access=_STALE_VALUE, obtained_at=time.time() - 60)
    calls: list[float] = []

    async def fake_refresh(*, access_token, refresh_token, age_seconds):
        del access_token, refresh_token
        calls.append(age_seconds)
        if age_seconds < 2400:
            return True
        manager._access_token = _FRESH_VALUE
        return True

    manager._oauth = MagicMock(
        refresh_if_stale=fake_refresh,
        is_rejected_by_content_system=AsyncMock(return_value=True),
    )

    ok = await manager.ensure_valid_for_download("1549831584")
    assert ok is True
    assert manager.access_token == _FRESH_VALUE
    assert len(calls) == 2
    assert calls[0] < 2400
    assert calls[1] == float("inf")
    manager._oauth.is_rejected_by_content_system.assert_awaited_once_with(
        "1549831584",
        _STALE_VALUE,
    )


@pytest.mark.asyncio
async def test_ensure_valid_fails_fast_when_forced_refresh_fails() -> None:
    """If the forced refresh fails after a 401 probe, report unauthenticated immediately."""
    manager = _make_manager(access=_STALE_VALUE, obtained_at=time.time() - 30)

    async def fake_refresh(*, access_token, refresh_token, age_seconds):
        del access_token, refresh_token
        return age_seconds < 2400

    manager._oauth = MagicMock(
        refresh_if_stale=fake_refresh,
        is_rejected_by_content_system=AsyncMock(return_value=True),
    )

    ok = await manager.ensure_valid_for_download("1549831584")
    assert ok is False


@pytest.mark.asyncio
async def test_ensure_valid_skips_probe_when_stale_refresh_just_rotated_token() -> None:
    """When refresh_if_stale already obtained a brand-new token, don't probe unnecessarily."""
    manager = _make_manager(access=_STALE_VALUE, obtained_at=time.time() - 5000)

    async def fake_refresh(*, access_token, refresh_token, age_seconds):
        del access_token, refresh_token, age_seconds
        manager._access_token = _FRESH_VALUE
        return True

    probe = AsyncMock(return_value=False)
    manager._oauth = MagicMock(
        refresh_if_stale=fake_refresh,
        is_rejected_by_content_system=probe,
    )

    ok = await manager.ensure_valid_for_download("1549831584")
    assert ok is True
    probe.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_valid_passes_through_when_probe_accepts_token() -> None:
    """A valid token proceeds without triggering an unnecessary OAuth refresh."""
    manager = _make_manager(access=_FRESH_VALUE, obtained_at=time.time() - 120)
    calls: list[float] = []

    async def fake_refresh(*, access_token, refresh_token, age_seconds):
        del access_token, refresh_token
        calls.append(age_seconds)
        return True

    manager._oauth = MagicMock(
        refresh_if_stale=fake_refresh,
        is_rejected_by_content_system=AsyncMock(return_value=False),
    )

    ok = await manager.ensure_valid_for_download("1549831584")
    assert ok is True
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_oauth_is_rejected_only_on_401(monkeypatch: pytest.MonkeyPatch) -> None:
    """Content-system probe flags HTTP 401 and ignores 200 or transient network None."""
    oauth = _TokenOAuth(
        config=SimpleNamespace(user_agent="test"),  # type: ignore[arg-type]
        save_callback=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "unifideck.stores.gog.tokens.oauth.probe_http_status",
        AsyncMock(return_value=401),
    )
    assert await oauth.is_rejected_by_content_system("1549831584", _STALE_VALUE) is True

    monkeypatch.setattr(
        "unifideck.stores.gog.tokens.oauth.probe_http_status",
        AsyncMock(return_value=200),
    )
    assert await oauth.is_rejected_by_content_system("1549831584", _FRESH_VALUE) is False

    monkeypatch.setattr(
        "unifideck.stores.gog.tokens.oauth.probe_http_status",
        AsyncMock(return_value=None),
    )
    assert await oauth.is_rejected_by_content_system("1549831584", _FRESH_VALUE) is False


@pytest.mark.asyncio
async def test_gogdl_credentials_preserve_real_obtained_at() -> None:
    """gogdl must receive the real obtained_at timestamp, not a fabricated time.time()."""
    obtained_at = time.time() - 3200.0
    manager = _make_manager(
        access=_FRESH_VALUE,
        refresh=_REFRESH_VALUE,
        obtained_at=obtained_at,
    )
    _env, creds_path, cleanup = await manager.acquire_gogdl_creds()
    try:
        raw = await asyncio.to_thread(Path(creds_path).read_text, encoding="utf-8")
        data = json.loads(raw)
        entry = data["46899977096215655"]
        assert entry["loginTime"] == pytest.approx(obtained_at, abs=0.01)
        assert entry["created_at"] == pytest.approx(obtained_at, abs=0.01)
    finally:
        await cleanup()


def test_token_age_uses_persisted_obtained_at_over_file_mtime(tmp_path: Path) -> None:
    """Even if gog_token.json was just rewritten, obtained_at reflects real token age."""
    token_file = tmp_path / "gog_token.json"
    token_file.write_text("{}", encoding="utf-8")
    manager = _make_manager(obtained_at=time.time() - 3000.0)
    manager._config = GOGConfig(token_file=str(token_file))

    age = manager.get_token_age_seconds()
    assert age >= 2995.0
