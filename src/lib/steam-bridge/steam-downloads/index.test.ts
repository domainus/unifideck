// @vitest-environment jsdom
/**
 * Boot of the Steam downloads integration: off (and said so) when Steam's
 * store is missing; on, merged and fully reversible when it is there.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ours, queue, steamItem, steamOverview } from "./test-helpers";

const callMock = vi.fn(() => Promise.resolve({ success: true, data: {} }));
vi.mock("@decky/api", () => ({ call: (...a: unknown[]) => callMock(...(a as [])) }));

const snapshot = { queue: null as unknown, loading: false };
const listeners = new Set<() => void>();
vi.mock("../../../stores/download-store", () => ({
  downloadStore: {
    getSnapshot: () => snapshot,
    subscribe: (l: () => void) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    refetch: vi.fn(() => Promise.resolve()),
  },
}));
vi.mock("../../library-filters", () => ({
  resolveAppIdFromStoreGame: (_s: string, id: string) => 3_000_000_000 + Number(id),
}));
let fakeStore: unknown = null;
vi.mock("./store-shim", async (orig) => ({
  ...(await orig<typeof import("./store-shim")>()),
  findDownloadsStore: () => fakeStore,
}));

vi.mock("../../../components/modals/cancel-download-confirm", () => ({
  confirmCancelDownload: () => Promise.resolve(true),
}));
vi.mock("../../../services/show-toast", () => ({ showToast: vi.fn() }));
import { isSteamDownloadsActive, startSteamDownloads } from "./index";
import { resetSurfaceReports, surfaceReports } from "../steam-modules/health";

class FakeMap<V> {
  data = new Map<string, V>();
  get(k: string) {
    return this.data.get(k);
  }
  set(k: string, v: V) {
    this.data.set(k, v);
    return this;
  }
}

function makeStore() {
  const s = {
    m_DownloadItems: new FakeMap<unknown>(),
    m_DownloadOverview: new FakeMap<unknown>(),
    m_DownloadHistory: new FakeMap<unknown>(),
    m_fnCallbackDownloadItemsChanged: { Dispatch: vi.fn() },
    RegisterForDownloadItemsUpdate: () => undefined,
  };
  s.m_DownloadItems.data.set("0", [steamItem(570, { queue_index: 0 })]);
  s.m_DownloadOverview.data.set("0", steamOverview());
  s.m_DownloadHistory.data.set("0", []);
  return s;
}

const w = window as unknown as Record<string, unknown>;

beforeEach(() => {
  resetSurfaceReports();
  vi.useFakeTimers();
  vi.spyOn(console, "warn").mockImplementation(() => undefined);
  vi.spyOn(console, "log").mockImplementation(() => undefined);
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  fakeStore = null;
  delete w.SteamClient;
});

describe("startSteamDownloads", () => {
  it("is off, and says what is lost, without Steam's store", () => {
    w.SteamClient = { Downloads: {} };
    expect(startSteamDownloads()).toBeNull();
    const r = surfaceReports()["steam-downloads"];
    expect(r.state).toBe("off");
    expect(r.cost).toMatch(/Downloads page/);
    expect(isSteamDownloadsActive()).toBe(false);
  });

  it("merges our queue into Steam's store and undoes it on dispose", () => {
    const store = makeStore();
    fakeStore = store;
    const nativePause = vi.fn();
    w.SteamClient = { Downloads: { PauseAppUpdate: nativePause } };
    const running = ours("1", { status: "running", progress_percent: 10, total_bytes: 100 });
    snapshot.queue = queue({ current: running, active: [running], queued: [ours("2")] });

    const dispose = startSteamDownloads();
    expect(dispose).toBeTypeOf("function");
    expect(surfaceReports()["steam-downloads"].state).toBe("ok");
    expect(isSteamDownloadsActive()).toBe(true);

    const items = store.m_DownloadItems.get("0") as Array<{ appid: number; queue_index: number }>;
    expect(items.map((i) => [i.appid, i.queue_index])).toEqual([
      [570, 1],
      [3_000_000_001, 0],
      [3_000_000_002, 2],
    ]);
    expect((store.m_DownloadOverview.get("0") as { update_appid: number }).update_appid).toBe(
      3_000_000_001,
    );
    expect(w.__unifideckSteamDownloads).toBeDefined();

    // Steam's own pause on our row never reaches Steam.
    void (
      w.SteamClient as { Downloads: Record<string, (...a: unknown[]) => unknown> }
    ).Downloads.PauseAppUpdate(3_000_000_001, "0");
    expect(nativePause).not.toHaveBeenCalled();
    expect(callMock).toHaveBeenCalledWith("pause_download", "epic", "1");

    // Our queue changes → re-merged after the coalescing delay.
    snapshot.queue = queue();
    for (const l of listeners) l();
    vi.advanceTimersByTime(200);
    expect((store.m_DownloadItems.get("0") as unknown[]).length).toBe(1);

    dispose!();
    expect(isSteamDownloadsActive()).toBe(false);
    expect(w.__unifideckSteamDownloads).toBeUndefined();
    expect(store.m_DownloadItems.get("0")).toEqual([steamItem(570, { queue_index: 0 })]);
    expect((w.SteamClient as { Downloads: Record<string, unknown> }).Downloads.PauseAppUpdate).toBe(
      nativePause,
    );
  });

  it("keeps a Steam download below Unifideck queued downloads after drag and subsequent Steam ticks", () => {
    const store = makeStore();
    fakeStore = store;
    const nativeSetQueue = vi.fn();
    w.SteamClient = { Downloads: { SetQueueIndex: nativeSetQueue } };
    const running = ours("1", { status: "running", progress_percent: 10, total_bytes: 100 });
    snapshot.queue = queue({
      current: running,
      active: [running],
      queued: [ours("2"), ours("3")],
    });

    const dispose = startSteamDownloads()!;
    // Initially: 0=A (hero), 1=570 (Steam), 2=B, 3=C
    const initial = (
      store.m_DownloadItems.get("0") as Array<{ appid: number; queue_index: number }>
    )
      .slice()
      .sort((a, b) => a.queue_index - b.queue_index)
      .map((i) => [i.appid, i.queue_index]);
    expect(initial).toEqual([
      [3_000_000_001, 0],
      [570, 1],
      [3_000_000_002, 2],
      [3_000_000_003, 3],
    ]);

    // Drag Steam 570 below Unifideck C (target queue_index 3)
    (
      w.SteamClient as { Downloads: Record<string, (...a: unknown[]) => unknown> }
    ).Downloads.SetQueueIndex(570, 3, "0");

    // Steam sends another OnDownloadItems tick with 570 still at native index 0
    store.m_DownloadItems.set("0", [steamItem(570, { queue_index: 0 })]);

    const afterTick = (
      store.m_DownloadItems.get("0") as Array<{ appid: number; queue_index: number }>
    )
      .slice()
      .sort((a, b) => a.queue_index - b.queue_index)
      .map((i) => [i.appid, i.queue_index]);
    expect(afterTick).toEqual([
      [3_000_000_001, 0],
      [3_000_000_002, 1],
      [3_000_000_003, 2],
      [570, 3],
    ]);

    dispose();
  });

  it("bridges merged items and hero overview into Steam-Enhanced SE.downloadFeed", () => {
    const store = makeStore();
    fakeStore = store;
    w.SteamClient = { Downloads: { SetQueueIndex: vi.fn() } };
    const feed = { items: null as unknown, overview: null as unknown };
    const schedule = vi.fn();
    w.__se = { downloadFeed: feed };
    w.__seDownloadsParts = { live: { liveOverview: null }, schedule };
    const running = ours("1", { status: "running", progress_percent: 25, total_bytes: 200 });
    snapshot.queue = queue({ current: running, active: [running], queued: [ours("2")] });

    const dispose = startSteamDownloads()!;
    try {
      // Simulate Steam-Enhanced's own native callback overwriting feed.items/overview
      feed.items = [{ remote_client_id: "0", item_data: [steamItem(570, { queue_index: 0 })] }];
      feed.overview = steamOverview({ update_appid: 0, paused: true });

      const buckets = feed.items as Array<{
        remote_client_id: string;
        item_data: Array<{ appid: number; queue_index: number }>;
      }>;
      expect(buckets[0].item_data.map((i) => i.appid)).toContain(3_000_000_001);
      expect(buckets[0].item_data.map((i) => i.appid)).toContain(3_000_000_002);
      expect((feed.overview as { update_appid: number; paused: boolean }).update_appid).toBe(
        3_000_000_001,
      );
      expect((feed.overview as { paused: boolean }).paused).toBe(false);
      expect(schedule).toHaveBeenCalled();
    } finally {
      dispose();
      delete w.__se;
      delete w.__seDownloadsParts;
    }
  });
});
