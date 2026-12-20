"""Tests for SteamGridDB HTTP rate-limit gate, Retry-After, and exponential backoff."""
from __future__ import annotations

from typing import Any

import pytest

from unifideck.steam.http_retry import RateLimitGate
from unifideck.steam.steamgriddb import http as sgdb_http


class _FakeResponse:
    def __init__(
        self,
        status: int,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self._payload = payload or {}
        self.headers = headers or {}

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *_a: Any) -> None:
        return None

    async def json(self) -> dict[str, Any]:
        return self._payload


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def get(self, *_a: Any, **_kw: Any) -> _FakeResponse:
        self.calls += 1
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_429_respects_retry_after_trips_gate_and_recovers(monkeypatch) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    monkeypatch.setattr(sgdb_http.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(sgdb_http, "MIN_REQUEST_SPACING_S", 0.0)
    monkeypatch.setattr(sgdb_http.random, "uniform", lambda _a, _b: 0.25)

    gate = RateLimitGate()
    tripped: list[float] = []
    orig_trip = gate.trip

    def _record_trip(delay: float) -> None:
        tripped.append(delay)
        orig_trip(0.0)  # don't block test wall clock

    gate.trip = _record_trip  # type: ignore[method-assign]

    sess = _FakeSession([
        _FakeResponse(429, headers={"Retry-After": "3"}),
        _FakeResponse(200, payload={"success": True, "data": [{"id": 42}]}),
    ])

    result = await sgdb_http.sgdb_get_json(
        sess,  # type: ignore[arg-type]
        "https://www.steamgriddb.com/api/v2/search/autocomplete/portal",
        "test-key",
        gate=gate,
    )

    assert result == {"success": True, "data": [{"id": 42}]}
    assert sess.calls == 2
    assert tripped == [3.25]
    assert sleeps == [3.25]


@pytest.mark.asyncio
async def test_503_uses_exponential_backoff_and_recovers(monkeypatch) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    monkeypatch.setattr(sgdb_http.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(sgdb_http, "MIN_REQUEST_SPACING_S", 0.0)
    monkeypatch.setattr(sgdb_http.random, "uniform", lambda _a, _b: 0.0)

    gate = RateLimitGate()
    gate.trip = lambda _d: None  # type: ignore[method-assign]

    sess = _FakeSession([
        _FakeResponse(503),
        _FakeResponse(503),
        _FakeResponse(200, payload={"success": True, "data": []}),
    ])

    result = await sgdb_http.sgdb_get_json(
        sess,  # type: ignore[arg-type]
        "https://www.steamgriddb.com/api/v2/icons/game/1",
        "test-key",
        gate=gate,
    )

    assert result == {"success": True, "data": []}
    assert sess.calls == 3
    assert sleeps == [1.5, 3.0]


@pytest.mark.asyncio
async def test_401_fails_fast_without_retrying(monkeypatch) -> None:
    monkeypatch.setattr(sgdb_http, "MIN_REQUEST_SPACING_S", 0.0)
    gate = RateLimitGate()
    sess = _FakeSession([_FakeResponse(401), _FakeResponse(200)])

    result = await sgdb_http.sgdb_get_json(
        sess,  # type: ignore[arg-type]
        "https://www.steamgriddb.com/api/v2/icons/game/1",
        "bad-key",
        gate=gate,
    )

    assert result is None
    assert sess.calls == 1


def test_parse_retry_after_clamps_numeric_values() -> None:
    assert sgdb_http.parse_retry_after("5") == 5.0
    assert sgdb_http.parse_retry_after("999") == sgdb_http.MAX_RETRY_AFTER_S
    assert sgdb_http.parse_retry_after("not-a-date") is None
    assert sgdb_http.parse_retry_after("") is None
