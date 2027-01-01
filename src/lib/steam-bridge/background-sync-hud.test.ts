// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const callMock = vi.fn().mockResolvedValue({ ok: true });
const notifyCancelRequestedMock = vi.fn();
const listeners = new Set<() => void>();
let snapshot = {
  progress: null as Record<string, unknown> | null,
  isSyncing: false,
  isCancelling: false,
  failedStores: [] as string[],
};

vi.mock("@decky/api", () => ({
  call: (...args: unknown[]) => callMock(...args),
}));

vi.mock("i18next", () => ({
  default: {
    t: (key: string, opts?: Record<string, unknown> | string) => {
      if (key === "librarySync.artworkDownloaded" && typeof opts === "object") {
        return `Artwork: ${opts.synced}/${opts.total}`;
      }
      if (key === "sync.downloadingArtwork" && typeof opts === "object") {
        return `Downloading artwork: ${opts.game}`;
      }
      if (key === "downloadsTab.adaptive" && typeof opts === "object")
        return "Adaptive download · Connections " + opts.streams;
      if (key === "steamGridDB.fetching") return "Fetching missing artwork…";
      if (key === "sync.completed") return "Sync complete";
      if (key === "steamGridDB.cancelFetch") return "Cancel Artwork Fetch";
      return typeof opts === "string" ? opts : key;
    },
  },
}));

vi.mock("../../stores/sync-store", () => ({
  syncStore: {
    getSnapshot: () => snapshot,
    subscribe: (fn: () => void) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    cancel: () => {
      notifyCancelRequestedMock();
      return callMock("cancel_sync");
    },
  },
}));

import { buildHudViewModel, startBackgroundSyncHud } from "./background-sync-hud";

function emitSnapshot(next: typeof snapshot) {
  snapshot = next;
  for (const fn of listeners) fn();
}

describe("background-sync-hud", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    callMock.mockClear();
    notifyCancelRequestedMock.mockClear();
    listeners.clear();
    document.body.innerHTML = "";
    document.head.innerHTML = "";
    snapshot = {
      progress: null,
      isSyncing: false,
      isCancelling: false,
      failedStores: [],
    };
    (window as unknown as Record<string, unknown>).MILLENNIUM_API = {};
  });

  afterEach(() => {
    vi.useRealTimers();
    delete (window as unknown as Record<string, unknown>).MILLENNIUM_API;
  });

  it("leaves Decky downloads and sync to the existing panels", () => {
    delete (window as unknown as Record<string, unknown>).MILLENNIUM_API;
    const subscribe = vi.fn();
    const stop = startBackgroundSyncHud({
      getSnapshot: () => ({ queue: null, loading: false }),
      subscribe,
    });
    emitSnapshot({ ...snapshot, isSyncing: true });
    expect(subscribe).not.toHaveBeenCalled();
    expect(listeners.size).toBe(0);
    expect(document.getElementById("unifideck-bg-sync-hud")).toBeNull();
    stop();
  });

  it("shows live artwork progress on the desktop window and hides after completion", () => {
    const stop = startBackgroundSyncHud();
    expect(document.getElementById("unifideck-bg-sync-hud")).toBeNull();

    emitSnapshot({
      isSyncing: true,
      isCancelling: false,
      failedStores: [],
      progress: {
        status: "artwork",
        artwork_synced: 12,
        artwork_total: 40,
        progress_percent: 69,
        current_game: {
          label: "sync.downloadingArtwork",
          values: { game: "Shenmue 3" },
        },
      },
    });

    const hud = document.getElementById("unifideck-bg-sync-hud");
    expect(hud).not.toBeNull();
    expect(hud?.getAttribute("data-state")).toBe("active");
    expect(hud?.querySelector(".ud-hud-label")?.textContent).toBe("Downloading artwork: Shenmue 3");
    expect(hud?.querySelector(".ud-hud-counter")?.textContent).toBe("Artwork: 12/40");
    expect(hud?.querySelector(".ud-hud-pct")?.textContent).toBe("69%");

    emitSnapshot({
      isSyncing: false,
      isCancelling: false,
      failedStores: [],
      progress: {
        status: "complete",
        artwork_synced: 40,
        artwork_total: 40,
        progress_percent: 100,
      },
    });
    expect(document.getElementById("unifideck-bg-sync-hud")?.getAttribute("data-state")).toBe(
      "done",
    );

    vi.advanceTimersByTime(4500);
    expect(document.getElementById("unifideck-bg-sync-hud")).toBeNull();
    stop();
  });

  it("cancels an active background sync when the × button is clicked", () => {
    const stop = startBackgroundSyncHud();
    emitSnapshot({
      isSyncing: true,
      isCancelling: false,
      failedStores: [],
      progress: { status: "artwork", artwork_synced: 5, artwork_total: 20 },
    });

    const btn = document.querySelector<HTMLButtonElement>("#unifideck-bg-sync-hud .ud-hud-cancel");
    btn?.click();
    expect(notifyCancelRequestedMock).toHaveBeenCalledTimes(1);
    expect(callMock).toHaveBeenCalledWith("cancel_sync");
    stop();
  });

  it("shows an immediate starting indicator even before progress leaves terminal status", () => {
    const vm = buildHudViewModel(
      {
        isSyncing: true,
        isCancelling: false,
        restartRequired: false,
        failedStores: [],
        progress: { status: "complete" } as never,
      },
      false,
    );
    expect(vm.visible).toBe(true);
    expect(vm.label).toBe("librarySync.syncing");
    expect(vm.barWidthPct).toBe(14);
  });

  it("restores the manual top layer if Steam hides the HUD", () => {
    const stop = startBackgroundSyncHud();
    emitSnapshot({ ...snapshot, isSyncing: true });
    const hud = document.getElementById("unifideck-bg-sync-hud")!;
    const show = vi.fn();
    hud.showPopover = show;
    hud.matches = vi
      .fn()
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);
    emitSnapshot(snapshot);
    expect(hud.getAttribute("popover")).toBe("manual");
    emitSnapshot(snapshot);
    expect(show).toHaveBeenCalledTimes(1);
    emitSnapshot(snapshot);
    expect(show).toHaveBeenCalledTimes(2);
    stop();
  });

  it.each(["cancelled", "error"])("does not claim success after %s", (status) => {
    const stop = startBackgroundSyncHud();
    emitSnapshot({ ...snapshot, isSyncing: true });
    emitSnapshot({ ...snapshot, isSyncing: false, progress: { status } });
    const hud = document.getElementById("unifideck-bg-sync-hud")!;
    expect(hud.dataset.state).toBe("stopped");
    expect(hud.querySelector("button")?.getAttribute("aria-label")).toBe("common.close");
    hud.querySelector("button")!.click();
    expect(callMock).not.toHaveBeenCalled();
    expect(hud.isConnected).toBe(false);
    stop();
  });

  it("uses phase progress after artwork and waits for the final poll", () => {
    const stop = startBackgroundSyncHud();
    emitSnapshot({
      ...snapshot,
      isSyncing: true,
      progress: {
        status: "proton_meta",
        artwork_synced: 40,
        artwork_total: 40,
        progress_percent: 92,
      },
    });
    expect(document.querySelector(".ud-hud-pct")?.textContent).toBe("92%");
    emitSnapshot({ ...snapshot, isSyncing: false });
    expect(document.querySelector(".ud-hud-pct")).toBeNull();
    emitSnapshot({ ...snapshot, progress: { status: "complete" } });
    expect(document.querySelector(".ud-hud-pct")?.textContent).toBe("100%");
    stop();
  });

  it("shows reconnecting with the saved percentage until bytes flow again", () => {
    const row = {
      game_title: "Example",
      store: "dmm",
      status: "running",
      download_phase: "downloading",
      phase_message: "reconnecting",
      progress_percent: 15,
      speed_mbps: 0,
      eta_seconds: 0,
    };
    const stop = startBackgroundSyncHud(
      {
        getSnapshot: () => ({ queue: { active: [row] }, loading: false } as never),
        subscribe: () => () => {},
      },
      vi.fn(),
    );
    const button = document.querySelector(".ud-hud-download")!;
    expect(button.textContent).toContain("downloadsTab.reconnecting");
    expect(button.textContent).toContain("15%");
    expect(button.textContent).not.toContain("downloadsTab.speedMbps");
    row.phase_message = "adaptive:2";
    row.speed_mbps = 3;
    emitSnapshot({ ...snapshot });
    expect(button.textContent).toContain("Adaptive download · Connections 2");
    expect(button.textContent).toContain("downloadsTab.speedMbps");
    row.phase_message = "";
    emitSnapshot({ ...snapshot });
    expect(button.textContent).not.toContain("downloadsTab.reconnecting");
    stop();
  });

  it("opens the matching panel for a concurrent extraction and sync", () => {
    const open = vi.fn();
    const row = {
      game_title: "Example",
      status: "running",
      download_phase: "extracting",
      progress_percent: 100,
      speed_mbps: 0,
      eta_seconds: 0,
      store: "dlsite",
    };
    const stop = startBackgroundSyncHud(
      {
        getSnapshot: () => ({ queue: { active: [row] }, loading: false } as never),
        subscribe: () => () => {},
      },
      open,
    );
    const button = document.querySelector<HTMLButtonElement>(".ud-hud-download")!;
    expect(button.textContent).toContain("Example");
    button.click();
    expect(open).toHaveBeenCalledWith("downloads");
    emitSnapshot({ ...snapshot, isSyncing: true });
    document.querySelector<HTMLElement>(".ud-hud-track")!.click();
    expect(open).toHaveBeenLastCalledWith("settings");
    expect(button.hidden).toBe(false);
    stop();
  });
});
