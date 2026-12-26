"""services/download/recovery.py — Crash-safe persistence & restart recovery.

Keeps active (non-terminal, non-warming) downloads persisted at the head of
``download_queue.json`` and checkpoints progress periodically so an abrupt
Steam restart, plugin reload, daemon restart, or power loss never loses an
in-progress or queued download.

On graceful ``DownloadService.stop()``, active downloads are cleanly paused
back to the head of the queue so store CLIs / HTTP stream tasks flush their
resume state before exit. On boot, any item still marked ``"running"`` from
an ungraceful exit is normalized back to ``"queued"`` with its resume base
intact (for pausable stores) or reset to 0% (for non-pausable stores).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from unifideck.core.store_capabilities import (
    PAUSABLE_STORES,
    RESUME_REPORTS_REMAINING_STORES,
)
from unifideck.launcher.wrapper_stores import uses_manual_download_phase

from .models import DownloadItem
from .worker_helpers import track_task

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"complete", "failed", "cancelled"})
_CHECKPOINT_INTERVAL_S = 5.0


def _item_key(item: DownloadItem) -> str:
    return f"{item.store}:{item.game_id}"


def _is_manual_item(item: DownloadItem) -> bool:
    return uses_manual_download_phase(item.store) or item.download_phase == "manual"


def persistable_items(
    running: dict[str, DownloadItem],
    queue: list[DownloadItem],
    warming: set[str],
) -> list[DownloadItem]:
    """Return active non-warming downloads ahead of pending queue items."""
    out: list[DownloadItem] = []
    seen: set[str] = set()
    for key, item in running.items():
        if key in warming or item.status in TERMINAL_STATUSES:
            continue
        if _is_manual_item(item):
            continue
        seen.add(key)
        out.append(item)
    for item in queue:
        key = _item_key(item)
        if key in seen or item.status in TERMINAL_STATUSES:
            continue
        seen.add(key)
        out.append(item)
    return out


def prepare_item_for_requeue(
    item: DownloadItem,
    *,
    target_status: str = "queued",
) -> None:
    """Normalize an interrupted/paused item so the worker can resume it."""
    item.status = target_status
    item.speed_mbps = 0.0
    item.disk_mbps = 0.0
    item.eta_seconds = 0
    item.start_time = None
    item.end_time = None
    item.error = ""
    item.download_phase = "downloading"

    if item.store in PAUSABLE_STORES:
        if item.store in RESUME_REPORTS_REMAINING_STORES and item.progress > 0:
            item.resume_base_percent = item.progress
            item.resume_base_bytes = item.downloaded_bytes
    else:
        item.progress = 0.0
        item.downloaded_bytes = 0
        item.disk_bytes = 0
        item.resume_base_percent = 0.0
        item.resume_base_bytes = 0


def recover_persisted_queue(
    items: list[DownloadItem],
) -> tuple[list[DownloadItem], int]:
    """Normalize loaded queue items after a restart or crash.

    Returns ``(recovered_items, interrupted_count)``.
    """
    recovered: list[DownloadItem] = []
    seen: set[str] = set()
    interrupted = 0
    for item in items:
        key = _item_key(item)
        if key in seen or item.status in TERMINAL_STATUSES:
            continue
        seen.add(key)
        if item.status == "running":
            if _is_manual_item(item):
                continue
            prepare_item_for_requeue(item, target_status="queued")
            interrupted += 1
        else:
            item.speed_mbps = 0.0
            item.disk_mbps = 0.0
            item.eta_seconds = 0
        recovered.append(item)
    return recovered, interrupted


async def requeue_running_for_shutdown(
    service: Any,
    *,
    settle_s: float = 3.0,
) -> int:
    """Gracefully pause running downloads back to the head of the queue."""
    warming: set[str] = getattr(service, "_warming", set())
    running: dict[str, DownloadItem] = getattr(service, "_running", {})
    running_tasks: dict[str, asyncio.Task[Any]] = getattr(service, "_running_tasks", {})
    pausing = service._control_state()["pausing"]

    active_entries: list[tuple[str, DownloadItem, asyncio.Task[Any] | None]] = []
    for key, item in list(running.items()):
        if key in warming or item.status in TERMINAL_STATUSES or _is_manual_item(item):
            continue
        pausing[key] = "queued"
        task = running_tasks.get(key)
        if task is not None and not task.done():
            task.cancel()
        active_entries.append((key, item, task))

    if not active_entries:
        return 0

    tasks = [t for _, _, t in active_entries if t is not None and not t.done()]
    if tasks:
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
            await asyncio.wait_for(
                asyncio.gather(*(asyncio.shield(t) for t in tasks), return_exceptions=True),
                settle_s,
            )

    # Safety net: if a task did not finish unwinding within settle_s, ensure
    # its item is still re-queued at the head before stop() saves the queue.
    for key, item, _task in reversed(active_entries):
        pausing.pop(key, None)
        if all(_item_key(q) != key for q in service._queue):
            prepare_item_for_requeue(item, target_status="queued")
            service._queue.insert(0, item)
        running.pop(key, None)
    return len(active_entries)


def maybe_checkpoint_queue(service: Any) -> asyncio.Task[Any] | None:
    """Schedule a throttled queue snapshot during active download progress."""
    now = time.monotonic()
    last = getattr(service, "_last_queue_checkpoint", None)
    if last is not None and now - float(last) < _CHECKPOINT_INTERVAL_S:
        return None
    service._last_queue_checkpoint = now
    save_method = getattr(service, "_save_queue", None)
    if callable(save_method):
        task: asyncio.Task[Any] = asyncio.create_task(save_method())
        track_task(task)
        return task
    return None


async def cleanup_cancelled_store_partials(
    registry: Any,
    store_name: str,
    game_id: str,
) -> None:
    """Invoke optional store-side partial cleanup on explicit user cancel."""
    store = registry.get_store(store_name) if registry is not None else None
    cleaner = getattr(store, "cleanup_partial_download", None)
    if not callable(cleaner):
        return
    try:
        res = cleaner(game_id)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        logger.debug(
            "[DownloadRecovery] partial cleanup failed for %s:%s",
            store_name,
            game_id,
            exc_info=True,
        )
