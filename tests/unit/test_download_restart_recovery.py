"""Restart & crash recovery for queued and in-progress downloads."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from unifideck.core.types import InstallResult
from unifideck.core.types.events import Events
from unifideck.services.download import DownloadService
from unifideck.services.download.models import DownloadItem
from unifideck.services.download.persistence import load_queue
from unifideck.services.download.recovery import maybe_checkpoint_queue
from unifideck.stores.shared.http_download import (
    find_completed_staged_part,
    resumable_download_part,
)


def _service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, store_name: str = "gog"):
    bus = MagicMock()
    bus.emit = AsyncMock()
    started: dict[str, asyncio.Event] = {}
    gates: dict[str, asyncio.Event] = {}

    async def _install(game_id: str, *_args: Any, progress_cb: Any = None, **_kwargs: Any):
        if progress_cb is not None:
            await progress_cb({
                "percentage": 45.0,
                "downloaded_bytes": 450,
                "total_bytes": 1000,
            })
        started.setdefault(game_id, asyncio.Event()).set()
        await gates.setdefault(game_id, asyncio.Event()).wait()
        return InstallResult(
            success=True,
            install_path=str(tmp_path / game_id),
            game_id=game_id,
        )

    store = MagicMock()
    store.install_game = AsyncMock(side_effect=_install)
    store.cleanup_partial_download = AsyncMock()
    registry = MagicMock()
    registry.get_store.return_value = store
    svc = DownloadService(bus, registry, str(tmp_path / "queue.json"), launcher_path="")
    monkeypatch.setattr(
        "unifideck.services.download.worker.build_installed_game",
        AsyncMock(return_value={"id": "x"}),
    )
    monkeypatch.setattr(
        "unifideck.services.download.worker.pick_new_install_proton",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "unifideck.services.download.worker.stale_installs.reconcile_for_install",
        lambda *_a: None,
    )
    svc.started = started  # type: ignore[attr-defined]
    svc.gates = gates  # type: ignore[attr-defined]
    svc.store = store  # type: ignore[attr-defined]
    svc._store_name = store_name  # type: ignore[attr-defined]
    return svc, bus


async def _tick(svc: DownloadService) -> list[str]:
    items = await svc._pop_ready_items()
    if items:
        await svc._dispatch_items(items)
    return [i.game_id for i in items]


async def _started(svc: Any, game_id: str) -> None:
    await asyncio.wait_for(svc.started.setdefault(game_id, asyncio.Event()).wait(), 5)


@pytest.mark.asyncio
async def test_graceful_stop_requeues_running_download_for_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, bus = _service(tmp_path, monkeypatch)
    svc._queue.append(DownloadItem(store="gog", game_id="a", install_path=str(tmp_path / "a")))
    svc._queue.append(DownloadItem(store="gog", game_id="b", install_path=str(tmp_path / "b")))
    await _tick(svc)
    await _started(svc, "a")

    await svc.stop()

    assert svc._finished == [], "re-queued download on shutdown must not enter history"
    cancelled = [
        c for c in bus.emit.call_args_list
        if c.args and c.args[0] == Events.DOWNLOAD_CANCELLED
    ]
    assert cancelled == []

    # Simulate fresh process start after Steam/daemon restart.
    restarted, _bus2 = _service(tmp_path, monkeypatch)
    await restarted._load_queue()
    assert [(i.game_id, i.status) for i in restarted._queue] == [
        ("a", "queued"),
        ("b", "queued"),
    ]
    head = restarted._queue[0]
    assert head.progress == 45.0
    assert head.downloaded_bytes == 450
    assert head.resume_base_percent == 45.0
    assert head.resume_base_bytes == 450


@pytest.mark.asyncio
async def test_abrupt_crash_recovers_in_progress_download_from_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, _bus = _service(tmp_path, monkeypatch)
    svc._queue.append(DownloadItem(store="epic", game_id="e1", install_path=str(tmp_path / "e1")))
    svc._queue.append(DownloadItem(store="epic", game_id="e2", install_path=str(tmp_path / "e2")))
    await _tick(svc)
    await _started(svc, "e1")
    # Force an immediate checkpoint flush as if 5s had elapsed.
    svc._last_queue_checkpoint = None  # type: ignore[attr-defined]
    task = maybe_checkpoint_queue(svc)
    assert task is not None
    await task

    # Verify disk holds running item ahead of queued item without calling stop().
    raw = await load_queue(str(tmp_path / "queue.json"))
    assert [(i.game_id, i.status) for i in raw] == [("e1", "running"), ("e2", "queued")]

    # New process boots after sudden crash/SIGKILL.
    recovered, _bus2 = _service(tmp_path, monkeypatch)
    await recovered._load_queue()
    assert [(i.game_id, i.status) for i in recovered._queue] == [
        ("e1", "queued"),
        ("e2", "queued"),
    ]
    assert recovered._queue[0].resume_base_percent == 45.0
    assert recovered._queue[0].resume_base_bytes == 450

    # Cleanup original blocked task.
    for t in list(svc._running_tasks.values()):
        t.cancel()
    await asyncio.gather(*list(svc._running_tasks.values()), return_exceptions=True)


@pytest.mark.asyncio
async def test_non_pausable_store_requeues_cleanly_from_zero_on_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, _bus = _service(tmp_path, monkeypatch, store_name="itch")
    svc._queue.append(DownloadItem(store="itch", game_id="i1", install_path=str(tmp_path / "i1")))
    await _tick(svc)
    await _started(svc, "i1")
    await svc.stop()

    restarted, _bus2 = _service(tmp_path, monkeypatch, store_name="itch")
    await restarted._load_queue()
    assert [(i.game_id, i.status) for i in restarted._queue] == [("i1", "queued")]
    assert restarted._queue[0].progress == 0.0
    assert restarted._queue[0].downloaded_bytes == 0


@pytest.mark.asyncio
async def test_warming_item_is_not_redownloaded_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, _bus = _service(tmp_path, monkeypatch)
    svc._queue.append(DownloadItem(store="gog", game_id="done1", install_path=str(tmp_path / "done1")))
    await _tick(svc)
    await _started(svc, "done1")
    svc._warming.add("gog:done1")

    await svc.stop()

    restarted, _bus2 = _service(tmp_path, monkeypatch)
    await restarted._load_queue()
    assert restarted._queue == []

    for t in list(svc._running_tasks.values()):
        t.cancel()
    await asyncio.gather(*list(svc._running_tasks.values()), return_exceptions=True)


def test_download_dir_and_dlsite_jastusa_pausable_survive_serialization() -> None:
    for store in ("dlsite", "jastusa"):
        item = DownloadItem(
            store=store,
            game_id="g1",
            install_path="/games",
            download_dir="/staging",
        )
        d = item.to_dict()
        assert d["can_pause"] is True
        assert d["download_dir"] == "/staging"
        restored = DownloadItem.from_dict(d)
        assert restored.download_dir == "/staging"


@pytest.mark.asyncio
async def test_explicit_cancel_invokes_store_partial_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc, _bus = _service(tmp_path, monkeypatch, store_name="dlsite")
    svc._queue.append(DownloadItem(store="dlsite", game_id="RJ123", install_path=str(tmp_path / "RJ123")))
    await _tick(svc)
    await _started(svc, "RJ123")

    res = await svc.cancel("dlsite", "RJ123")
    assert res.success is True
    svc.store.cleanup_partial_download.assert_awaited_once_with("RJ123")


class _FakeContent:
    def __init__(self, chunks: list[bytes], *, cancel_after: int | None = None) -> None:
        self._chunks = chunks
        self._cancel_after = cancel_after

    async def iter_chunked(self, _size: int):
        for idx, chunk in enumerate(self._chunks):
            yield chunk
            if self._cancel_after is not None and idx + 1 >= self._cancel_after:
                raise asyncio.CancelledError


class _FakeResponse:
    def __init__(
        self,
        status: int,
        chunks: list[bytes],
        headers: dict[str, str],
        url: str,
        *,
        cancel_after: int | None = None,
    ) -> None:
        self.status = status
        self.headers = headers
        self.content_length = sum(len(c) for c in chunks)
        self.url = url
        self.content = _FakeContent(chunks, cancel_after=cancel_after)

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_resumable_http_download_preserves_part_and_resumes_with_range(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    full_payload = b"AAAA" + b"BBBB" + b"CCCC"
    seen_headers: list[dict[str, str]] = []

    class _FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, *, headers: dict[str, str] | None = None, **_kw: Any):
            self.calls += 1
            req_headers = dict(headers or {})
            seen_headers.append(req_headers)
            if self.calls == 1:
                return _FakeResponse(
                    200,
                    [b"AAAA", b"BBBB", b"CCCC"],
                    {
                        "Content-Length": str(len(full_payload)),
                        "Content-Disposition": 'attachment; filename="game.zip"',
                    },
                    url,
                    cancel_after=1,
                )
            assert req_headers.get("Range") == "bytes=4-"
            return _FakeResponse(
                206,
                [b"BBBB", b"CCCC"],
                {
                    "Content-Length": "8",
                    "Content-Range": f"bytes 4-11/{len(full_payload)}",
                },
                url,
            )

    session = _FakeSession()
    with pytest.raises(asyncio.CancelledError):
        await resumable_download_part(
            session,  # type: ignore[arg-type]
            "https://cdn.example/game.zip",
            staging=staging,
            part_key="part1",
            default_name="fallback.zip",
            error_label="Test",
        )

    assert (staging / "game.zip.part").read_bytes() == b"AAAA"
    assert not (staging / "game.zip").exists()

    # Resume picks up from byte 4 via Range: bytes=4- and completes atomically.
    dest, size = await resumable_download_part(
        session,  # type: ignore[arg-type]
        "https://cdn.example/game.zip",
        staging=staging,
        part_key="part1",
        default_name="fallback.zip",
        error_label="Test",
    )
    assert dest == staging / "game.zip"
    assert size == len(full_payload)
    assert dest.read_bytes() == full_payload
    assert not (staging / "game.zip.part").exists()
    assert seen_headers == [{}, {"Range": "bytes=4-"}]

    # Subsequent run reuses the completed file without making any HTTP request.
    assert find_completed_staged_part(staging, "part1") == (dest, len(full_payload))
    dest2, size2 = await resumable_download_part(
        session,  # type: ignore[arg-type]
        "https://cdn.example/game.zip",
        staging=staging,
        part_key="part1",
        default_name="fallback.zip",
        error_label="Test",
    )
    assert (dest2, size2) == (dest, len(full_payload))
    assert session.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "headers", "reason"), [
    (401, {}, "login expired"),
    (206, {"Content-Range": "bytes 4-7/8"}, "range"),
    (206, {"Content-Range": "bytes 0-3/8"}, "range"),
    (206, {"Content-Range": "bytes 0-7/8"}, "incomplete"),
    (200, {"Content-Length": "8"}, "incomplete"),
])
async def test_download_does_not_promote_expired_or_short_response(
    tmp_path: Path, status: int, headers: dict[str, str], reason: str,
) -> None:
    url = "https://cdn.example/game.zip"
    response = _FakeResponse(status, [b"AAAA"], headers, url)
    response.content_length = int(headers.get("Content-Length", "4"))
    session = MagicMock()
    session.get.return_value = response
    with pytest.raises(RuntimeError, match=reason):
        await resumable_download_part(
            session, url, staging=tmp_path, part_key="part1",
            default_name="game.zip", error_label="Test",
        )
    assert find_completed_staged_part(tmp_path, "part1") is None


@pytest.mark.asyncio
async def test_distinct_parts_with_same_server_filename_do_not_overwrite(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()

    class _SameNameSession:
        def get(self, url: str, **_kw: Any):
            payload = b"PART1" if url.endswith("/1") else b"PART2"
            return _FakeResponse(
                200,
                [payload],
                {
                    "Content-Length": str(len(payload)),
                    "Content-Disposition": 'attachment; filename="game.zip"',
                },
                url,
            )

    session = _SameNameSession()
    p1, _ = await resumable_download_part(
        session, "https://cdn.example/1", staging=staging,  # type: ignore[arg-type]
        part_key="part1", default_name="game.zip", error_label="Test",
    )
    p2, _ = await resumable_download_part(
        session, "https://cdn.example/2", staging=staging,  # type: ignore[arg-type]
        part_key="part2", default_name="game.zip", error_label="Test",
    )
    assert p1 != p2
    assert p1.read_bytes() == b"PART1"
    assert p2.read_bytes() == b"PART2"


@pytest.mark.asyncio
@pytest.mark.parametrize("honor_if_range", [True, False])
async def test_resume_restarts_when_remote_etag_changes(
    tmp_path: Path, honor_if_range: bool,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    seen_headers: list[dict[str, str]] = []

    class _VersionedSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, *, headers: dict[str, str] | None = None, **_kw: Any):
            self.calls += 1
            req_headers = dict(headers or {})
            seen_headers.append(req_headers)
            if self.calls == 1:
                return _FakeResponse(
                    200,
                    [b"AA", b"AA"],
                    {"Content-Length": "4", "ETag": '"v1"'},
                    url,
                    cancel_after=1,
                )
            if not honor_if_range and "Range" in req_headers:
                return _FakeResponse(
                    206,
                    [b"BB"],
                    {"Content-Length": "2", "Content-Range": "bytes 2-3/4", "ETag": '"v2"'},
                    url,
                )
            return _FakeResponse(
                200,
                [b"BBBB"],
                {"Content-Length": "4", "ETag": '"v2"'},
                url,
            )

    session = _VersionedSession()
    with pytest.raises(asyncio.CancelledError):
        await resumable_download_part(
            session, "https://cdn.example/game.zip", staging=staging,  # type: ignore[arg-type]
            part_key="part1", default_name="game.zip", error_label="Test",
        )

    dest, size = await resumable_download_part(
        session, "https://cdn.example/game.zip", staging=staging,  # type: ignore[arg-type]
        part_key="part1", default_name="game.zip", error_label="Test",
    )
    assert size == 4
    assert dest.read_bytes() == b"BBBB"
    assert seen_headers[1] == {"Range": "bytes=2-", "If-Range": '"v1"'}
    assert not (staging / "game.zip.part.meta").exists()

@pytest.mark.asyncio
async def test_payload_disconnect_resumes_automatically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    delay = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", delay)
    progress = AsyncMock()
    url = "https://cdn.example/game.zip"

    async def interrupted(_size: int):
        yield b"AAAA"
        raise aiohttp.ClientPayloadError("short body")

    first = _FakeResponse(200, [], {"ETag": '"v1"'}, url)
    first.content_length = 8
    first.content.iter_chunked = interrupted  # type: ignore[method-assign]
    second = _FakeResponse(206, [b"BBBB"], {"Content-Range": "bytes 4-7/8", "ETag": '"v1"'}, url)
    session = MagicMock()
    session.get.side_effect = [first, second]
    path, size = await resumable_download_part(
        session, url, staging=tmp_path, part_key="part1",
        default_name="game.zip", error_label="Test", progress_callback=progress,
    )
    assert session.get.call_args.kwargs["headers"] == {"Range": "bytes=4-", "If-Range": '"v1"'}
    assert size == 8 and path.read_bytes() == b"AAAABBBB"
    delay.assert_awaited_once_with(1)
    assert any(c.args[0].get("phase_message") == "reconnecting" for c in progress.await_args_list)
    assert progress.await_args.args[0]["phase_message"] == ""


@pytest.mark.asyncio
async def test_stalled_download_has_bounded_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    delay = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", delay)
    session = MagicMock()
    session.get.side_effect = aiohttp.ServerDisconnectedError()
    with pytest.raises(aiohttp.ServerDisconnectedError):
        await resumable_download_part(
            session, "https://cdn.example/game.zip", staging=tmp_path, part_key="part1",
            default_name="game.zip", error_label="Test",
        )
    assert [c.args[0] for c in delay.await_args_list] == [1, 2, 4, 8, 16]


@pytest.mark.asyncio
async def test_bounded_ranges_finish_only_after_last_byte(tmp_path: Path) -> None:
    url = "https://cdn.example/game.zip"
    session = MagicMock()
    progress = AsyncMock()
    session.get.side_effect = [
        _FakeResponse(206, [data], {"Content-Range": f"bytes {span}/10", "ETag": '"v1"'}, url)
        for span, data in [("0-3", b"abcd"), ("4-7", b"efgh"), ("8-9", b"ij")]
    ]
    dest, size = await resumable_download_part(
        session, url, staging=tmp_path, part_key="part1", range_bytes=4,
        default_name="game.zip", error_label="Test", progress_callback=progress,
    )
    assert size == 10 and dest.read_bytes() == b"abcdefghij"
    headers = [c.kwargs["headers"] for c in session.get.call_args_list]
    assert [h["Range"] for h in headers] == ["bytes=0-3", "bytes=4-7", "bytes=8-11"]
    assert headers[1]["If-Range"] == '"v1"'
    assert {c.args[0]["total_bytes"] for c in progress.await_args_list} == {10}
    assert [c.args[0]["percentage"] for c in progress.await_args_list[1::2]] == [40, 80, 100]


@pytest.mark.asyncio
async def test_bounded_ranges_reject_mismatched_second_response(tmp_path: Path) -> None:
    url = "https://cdn.example/game.zip"
    session = MagicMock()
    session.get.side_effect = [
        _FakeResponse(206, [b"abcd"], {"Content-Range": "bytes 0-3/8"}, url),
        _FakeResponse(206, [b"bad"], {"Content-Range": "bytes 4-6/7"}, url),
    ]
    with pytest.raises(RuntimeError, match="range"):
        await resumable_download_part(
            session, url, staging=tmp_path, part_key="part1", range_bytes=4,
            default_name="game.zip", error_label="Test",
        )
    assert find_completed_staged_part(tmp_path, "part1") is None
    assert (tmp_path / "game.zip.part").read_bytes() == b"abcd"


@pytest.mark.asyncio
async def test_adaptive_fallback_and_host_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unifideck.stores.shared.adaptive_ranges import RangePlan

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    url = "https://cdn.example/game.zip?private=signed"
    size = 1024 * 1024
    payload = b"A" * size + b"B" * size + b"C" * size + b"D" * size
    session = MagicMock()
    progress = AsyncMock()
    reads = 0
    second_done = asyncio.Event()

    def get(url: str, *, headers: dict[str, str], **_kw: Any):
        nonlocal reads
        reads += 1
        if reads <= 2:
            assert "Range" not in headers
            raise aiohttp.ServerDisconnectedError()
        start, end = map(int, headers["Range"][6:].split("-"))
        end = min(end, len(payload) - 1)
        data = payload[start:end + 1]
        resp = _FakeResponse(206, [data], {
            "Content-Range": f"bytes {start}-{end}/{len(payload)}", "ETag": '"v1"',
        }, url)

        async def read() -> bytes:
            # Force the later range to arrive first.
            if start == size:
                await asyncio.wait_for(second_done.wait(), timeout=1)
            else:
                second_done.set()
            return data

        resp.read = read  # type: ignore[attr-defined]
        return resp

    session.get.side_effect = get
    dest, length = await resumable_download_part(
        session, url, staging=tmp_path, part_key="part1", default_name="game.zip",
        error_label="Test", progress_callback=progress,
    )
    assert length == len(payload) and dest.read_bytes() == payload
    final = progress.await_args.args[0]
    assert final["phase_message"] == "adaptive:2"
    assert final["downloaded_bytes"] == final["total_bytes"] == len(payload)
    assert final["speed_bps"] > 0
    plan = RangePlan(size=size)
    await plan.select(url)
    for elapsed in (3.2, 1.5, 1.6):
        await plan.measured(elapsed)
    fresh = RangePlan()
    await fresh.select("https://cdn.example/another.zip")
    assert fresh.size == size // 2
    assert "signed" not in (tmp_path / "cache/unifideck/download_hosts.json").read_text()


@pytest.mark.asyncio
async def test_parallel_rejects_changed_second_range(tmp_path: Path) -> None:
    from unifideck.stores.shared.adaptive_ranges import fetch_pair

    url = "https://cdn.example/game.zip"
    path = tmp_path / "game.part"
    path.write_bytes(b"abcd")
    responses = []
    for start, tag in [(4, '"v1"'), (8, '"v2"')]:
        resp = _FakeResponse(206, [b"data"], {
            "Content-Range": f"bytes {start}-{start + 3}/12", "ETag": tag,
        }, url)
        resp.read = AsyncMock(return_value=b"data")  # type: ignore[attr-defined]
        responses.append(resp)
    session = MagicMock()
    session.get.side_effect = responses
    assert await fetch_pair(session, url, path, 4, 4, 12, '"v1"') == 0
    assert path.read_bytes() == b"abcd"
