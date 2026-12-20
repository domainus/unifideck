import { beforeEach, describe, expect, it, vi } from "vitest";

const callMock = vi.fn();
vi.mock("@decky/api", () => ({
  call: (...args: unknown[]) => callMock(...args),
}));

import {
  getIrohStoreSnapshot,
  isIrohActive,
  isSteamAppTrackedForIroh,
  refreshIrohStore,
  setIrohActiveLocal,
  setSteamAppTrackedLocal,
  subscribeIrohStore,
} from "./iroh-store";

describe("iroh-store", () => {
  beforeEach(() => {
    callMock.mockReset();
    setIrohActiveLocal(false, false);
    setSteamAppTrackedLocal(570, false);
    setSteamAppTrackedLocal(1245620, false);
  });

  it("tracks enabled + paired state and tracked Steam app IDs", () => {
    const listener = vi.fn();
    const unsub = subscribeIrohStore(listener);

    setIrohActiveLocal(true, false);
    expect(isIrohActive()).toBe(false);
    expect(isSteamAppTrackedForIroh(570)).toBe(false);

    setIrohActiveLocal(true, true);
    expect(isIrohActive()).toBe(true);

    setSteamAppTrackedLocal(570, true);
    expect(isSteamAppTrackedForIroh(570)).toBe(true);
    expect(isSteamAppTrackedForIroh(3000000001)).toBe(false);

    setSteamAppTrackedLocal(570, false);
    expect(isSteamAppTrackedForIroh(570)).toBe(false);
    expect(listener).toHaveBeenCalled();

    unsub();
  });

  it("hydrates from backend RPCs on refreshIrohStore", async () => {
    callMock
      .mockResolvedValueOnce({
        success: true,
        data: { enabled: true, paired: true },
      })
      .mockResolvedValueOnce({
        success: true,
        data: {
          games: [
            { app_id: "1245620", tracked: true },
            { app_id: "400", tracked: false },
          ],
        },
      });

    await refreshIrohStore();

    expect(getIrohStoreSnapshot().loaded).toBe(true);
    expect(isIrohActive()).toBe(true);
    expect(isSteamAppTrackedForIroh(1245620)).toBe(true);
    expect(isSteamAppTrackedForIroh(400)).toBe(false);
  });
});
