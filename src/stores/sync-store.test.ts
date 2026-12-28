/**
 * sync-store — the progress block must not freeze on the last poll taken
 * before the final post-sync phase finished.
 *
 * Post-sync counters (artwork, metadata, compat) reach the frontend only
 * through the 500ms `get_sync_progress` poll. The backend marks the run
 * complete in the same step that emits the last `post_sync_phase_changed`,
 * so the store used to stop polling one tick behind and keep
 * "Checking compatibility data… 1304 / 1305" on screen for good.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

vi.mock("@decky/api", () => ({ call: vi.fn() }));
vi.mock("@decky/ui", () => ({ showModal: vi.fn() }));
vi.mock("../components/modals/SteamRestartModal", () => ({
  SteamRestartModal: () => null,
}));
vi.mock("../hooks/useSyncCooldown", () => ({ setSyncCooldownMs: vi.fn() }));
let pendingRestartFlag = false;
vi.mock("../lib/steam-bridge/shortcut-icon-sync", () => ({
  SHORTCUTS_PENDING_RESTART_EVENT: "unifideck-shortcuts-pending-restart",
  syncShortcutIcons: vi.fn().mockResolvedValue({
    applied: 0,
    attempted: 0,
    supported: true,
  }),
  markShortcutsPendingRestart: vi.fn(() => {
    pendingRestartFlag = true;
  }),
  isShortcutsPendingRestart: vi.fn(() => pendingRestartFlag),
}));

type Handler = (payload: Record<string, unknown>) => void;
const handlers = new Map<string, Handler>();
vi.mock("../api/event-bus-client", () => ({
  EventBusClient: {
    subscribe: vi.fn((event: string, fn: Handler) => {
      handlers.set(event, fn);
      return () => handlers.delete(event);
    }),
    bumpToFast: vi.fn(),
  },
}));

import { call } from "@decky/api";
import { showModal } from "@decky/ui";
import {
  markShortcutsPendingRestart,
  syncShortcutIcons,
} from "../lib/steam-bridge/shortcut-icon-sync";
import { syncStore } from "./sync-store";

const callMock = vi.mocked(call);

function status(fields: Record<string, unknown>): unknown {
  return { success: true, error: null, data: fields };
}

const MID_COMPAT = {
  status: "proton_meta",
  syncing: true,
  compat_total: 1305,
  compat_synced: 1304,
};
const COMPLETE = {
  status: "complete",
  syncing: false,
  compat_total: 1305,
  compat_synced: 1305,
};

/** Let the store's un-awaited `_pollOnce()` promises settle. */
async function flush(): Promise<void> {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

function emit(event: string, payload: Record<string, unknown> = {}): void {
  const fn = handlers.get(event);
  if (!fn) throw new Error(`no subscriber for ${event}`);
  fn(payload);
}

describe("sync-store final post-sync phase", () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    callMock.mockReset();
    callMock.mockResolvedValue(status({ status: "idle", syncing: false }));
    syncStore.start();
    await flush();
    emit("sync_started", { registered_phases: ["proton_meta"], run_id: 7 });
    callMock.mockResolvedValue(status(MID_COMPAT));
    await vi.advanceTimersByTimeAsync(500);
    expect(syncStore.getSnapshot().progress?.compat_synced).toBe(1304);
  });

  afterEach(() => {
    syncStore.stop();
    handlers.clear();
    vi.useRealTimers();
  });

  it("releases cancellation when the backend refuses or disconnects", async () => {
    callMock.mockResolvedValueOnce(false);
    await syncStore.cancel();
    expect(syncStore.getSnapshot().isCancelling).toBe(false);
    callMock.mockRejectedValueOnce(new Error("offline"));
    await syncStore.cancel();
    expect(syncStore.getSnapshot().isCancelling).toBe(false);
  });

  it("skips overlapping timer polls and ignores a late response after completion", async () => {
    let resolve!: (raw: unknown) => void;
    callMock.mockClear().mockReturnValueOnce(
      new Promise((r) => {
        resolve = r;
      }),
    );
    await vi.advanceTimersByTimeAsync(1500);
    expect(callMock).toHaveBeenCalledTimes(1);
    callMock.mockResolvedValueOnce(status({ status: "complete", syncing: false }));
    await syncStore.refresh();
    resolve(status(MID_COMPAT));
    await flush();
    expect(syncStore.getSnapshot().isSyncing).toBe(false);
  });

  it("fetches the finished state instead of freezing on the last poll", async () => {
    callMock.mockResolvedValue(status(COMPLETE));
    emit("post_sync_phase_changed", { phase: "proton_meta", active: false, run_id: 7 });
    await flush();

    const snap = syncStore.getSnapshot();
    expect(snap.isSyncing).toBe(false);
    expect(snap.progress?.status).toBe("complete");
    expect(snap.progress?.compat_synced).toBe(1305);
  });

  it("stops polling once the backend reports the run finished", async () => {
    callMock.mockResolvedValue(status(COMPLETE));
    emit("post_sync_phase_changed", { phase: "proton_meta", active: false, run_id: 7 });
    await flush();
    const calls = callMock.mock.calls.length;

    await vi.advanceTimersByTimeAsync(5000);
    expect(callMock.mock.calls.length).toBe(calls);
  });

  it("keeps polling until the backend catches up", async () => {
    // The phase-done event can beat the backend's mark_complete by a tick.
    callMock.mockResolvedValueOnce(status(MID_COMPAT));
    callMock.mockResolvedValue(status(COMPLETE));
    emit("post_sync_phase_changed", { phase: "proton_meta", active: false, run_id: 7 });
    await flush();
    expect(syncStore.getSnapshot().progress?.status).toBe("proton_meta");

    await vi.advanceTimersByTimeAsync(500);
    const snap = syncStore.getSnapshot();
    expect(snap.progress?.status).toBe("complete");
    expect(snap.isSyncing).toBe(false);
  });
});

describe("sync-store progress events", () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    callMock.mockReset();
    callMock.mockResolvedValue(status({ status: "idle", syncing: false }));
    syncStore.start();
    await flush();
  });

  afterEach(() => {
    syncStore.stop();
    handlers.clear();
    vi.useRealTimers();
  });

  it("keeps the store rows and idle summary when a sync_progress event lands", async () => {
    callMock.mockResolvedValue(
      status({
        status: "syncing",
        syncing: true,
        stores: { gog: { state: "active", phase: "games", done: 0, total: 0, error: null } },
        store_summary: { epic: { count: 456, synced_at: null } },
        queued: null,
      }),
    );
    emit("sync_started", { registered_phases: [], run_id: 1 });
    await vi.advanceTimersByTimeAsync(500);
    expect(syncStore.getSnapshot().progress?.store_summary?.epic?.count).toBe(456);

    // The event's payload has no stores / store_summary / queued.
    emit("sync_progress", { store: "gog", progress_percent: 10, status: "syncing" });

    const progress = syncStore.getSnapshot().progress;
    expect(progress?.progress_percent).toBe(10);
    expect(progress?.store_summary?.epic?.count).toBe(456);
    expect(progress?.stores?.gog?.state).toBe("active");
  });
});

describe("sync-store restart prompt", () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    callMock.mockReset();
    vi.mocked(showModal).mockClear();
    callMock.mockResolvedValue(status({ status: "idle", syncing: false }));
    syncStore.start();
    await flush();
    emit("sync_started", { registered_phases: ["proton_meta"], run_id: 3 });
    // The reconcile wrote shortcuts, so Steam needs a restart.
    emit("shortcut_reconcile_complete", { added: 2, removed: 0, run_id: 3 });
  });

  afterEach(() => {
    syncStore.stop();
    handlers.clear();
    vi.useRealTimers();
  });

  it("asks for the restart when the run is cancelled after writing shortcuts", async () => {
    emit("sync_cancelled");
    await flush();
    expect(showModal).toHaveBeenCalledTimes(1);

    // A phase that still reports after the cancel must not ask again.
    emit("post_sync_phase_changed", { phase: "proton_meta", active: false, run_id: 3 });
    await flush();
    expect(showModal).toHaveBeenCalledTimes(1);
  });

  it("asks for a carried restart once a queued run turns out never to start", async () => {
    callMock.mockResolvedValue(
      status({ status: "proton_meta", syncing: true, queued: { kind: "force", stores: ["gog"] } }),
    );
    await vi.advanceTimersByTimeAsync(500);
    emit("post_sync_phase_changed", { phase: "proton_meta", active: false, run_id: 3 });
    await flush();
    expect(showModal).not.toHaveBeenCalled(); // held for the queued run

    // The queued store was unavailable: nothing started, nothing is queued.
    callMock.mockResolvedValue(status({ status: "complete", syncing: false, queued: null }));
    await syncStore.refresh();
    expect(showModal).toHaveBeenCalledTimes(1);
  });
});

describe("sync-store artwork restart prompt and live icon sync", () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    pendingRestartFlag = false;
    callMock.mockReset();
    vi.mocked(showModal).mockClear();
    vi.mocked(syncShortcutIcons).mockClear();
    vi.mocked(markShortcutsPendingRestart).mockClear();
    callMock.mockResolvedValue(status({ status: "idle", syncing: false }));
    syncStore.start();
    await flush();
  });

  afterEach(() => {
    syncStore.stop();
    handlers.clear();
    vi.useRealTimers();
  });

  it("pushes live shortcut icons and prompts Steam restart when artwork saves images", async () => {
    emit("sync_started", { registered_phases: ["artwork"], run_id: 11 });
    emit("post_sync_phase_changed", {
      phase: "artwork",
      active: false,
      saved: 42,
      run_id: 11,
    });
    await flush();

    expect(syncShortcutIcons).toHaveBeenCalledWith({ force: true });
    expect(showModal).toHaveBeenCalledTimes(1);
  });

  it("does not push live SetShortcutIcon when reconcile added/removed shortcuts (prevents VDF clobber)", async () => {
    emit("sync_started", { registered_phases: ["artwork"], run_id: 13 });
    emit("shortcut_reconcile_complete", { added: 2, removed: 0, run_id: 13 });
    emit("post_sync_phase_changed", {
      phase: "artwork",
      active: false,
      saved: 2,
      run_id: 13,
    });
    await flush();

    expect(markShortcutsPendingRestart).toHaveBeenCalledTimes(1);
    expect(syncShortcutIcons).not.toHaveBeenCalled();
    expect(showModal).toHaveBeenCalledTimes(1);
    expect(syncStore.getSnapshot().restartRequired).toBe(true);
  });

  it("keeps restartRequired latched across a subsequent zero-delta sync", async () => {
    emit("sync_started", { registered_phases: ["artwork"], run_id: 14 });
    emit("shortcut_reconcile_complete", { added: 3, removed: 0, run_id: 14 });
    emit("post_sync_phase_changed", {
      phase: "artwork",
      active: false,
      saved: 0,
      run_id: 14,
    });
    await flush();
    expect(syncStore.getSnapshot().restartRequired).toBe(true);

    // Subsequent sync finds all games already in shortcuts.vdf (added=0).
    emit("sync_started", { registered_phases: ["artwork"], run_id: 15 });
    emit("shortcut_reconcile_complete", { added: 0, removed: 0, run_id: 15 });
    emit("post_sync_phase_changed", {
      phase: "artwork",
      active: false,
      saved: 0,
      run_id: 15,
    });
    await flush();
    expect(syncStore.getSnapshot().restartRequired).toBe(true);
  });

  it("does not prompt restart when artwork saves zero images and no shortcuts changed", async () => {
    emit("sync_started", { registered_phases: ["artwork"], run_id: 12 });
    emit("post_sync_phase_changed", {
      phase: "artwork",
      active: false,
      saved: 0,
      run_id: 12,
    });
    await flush();

    expect(syncShortcutIcons).not.toHaveBeenCalled();
    expect(showModal).not.toHaveBeenCalled();
  });

  it("prompts Steam restart on boot title rename when SetShortcutName is unavailable", async () => {
    delete (globalThis as unknown as { SteamClient?: unknown }).SteamClient;
    emit("shortcut_reconcile_complete", { added: 0, removed: 0, renamed: 5 });
    await flush();

    expect(markShortcutsPendingRestart).toHaveBeenCalledTimes(1);
    expect(showModal).toHaveBeenCalledTimes(1);
  });

  it("skips restart latch on rename-only reconcile when SetShortcutName can apply live", async () => {
    (globalThis as unknown as { SteamClient?: unknown }).SteamClient = {
      Apps: { SetShortcutName: vi.fn() },
    };
    emit("shortcut_reconcile_complete", { added: 0, removed: 0, renamed: 5 });
    await flush();

    expect(markShortcutsPendingRestart).not.toHaveBeenCalled();
    expect(showModal).not.toHaveBeenCalled();
    delete (globalThis as unknown as { SteamClient?: unknown }).SteamClient;
  });
});
