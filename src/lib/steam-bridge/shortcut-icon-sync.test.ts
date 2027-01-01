/**
 * Regression tests for live shortcut icon push (`SteamClient.Apps.SetShortcutIcon`).
 *
 * Ensures Unifideck pushes on-disk PNG/JPG icons into Steam's live in-memory
 * shortcut table so sidebar icons appear immediately and survive normal Steam
 * shutdown/restart without Steam overwriting shortcuts.vdf with blank icons.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@decky/api", () => ({ call: vi.fn() }));

import { call } from "@decky/api";
import {
  isShortcutsPendingRestart,
  markShortcutsPendingRestart,
  refreshMountedSidebarIcons,
  resetShortcutIconSyncState,
  syncShortcutIcons,
} from "./shortcut-icon-sync";

const callMock = vi.mocked(call);
const NON_STEAM = 1073741824;

describe("syncShortcutIcons", () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const originalWindow = g.window;

  beforeEach(() => {
    callMock.mockReset();
    resetShortcutIconSyncState();
    g.window = {} as Record<string, unknown>;
  });

  it("restores managed Mac artwork over an embedded PE icon without changing the shortcut", async () => {
    const apps = { SetShortcutIcon: vi.fn(), RequestIconDataForApp: vi.fn() };
    const ov = {
      appid: -1242675615,
      app_type: NON_STEAM,
      icon_data: "embedded",
      icon_data_format: "ico",
    };
    g.window = { SteamClient: { Apps: apps }, appStore: { m_mapApps: new Map([[ov.appid, ov]]) } };
    callMock.mockResolvedValue({
      success: true,
      data: {
        icons: { "3052291681": "/grid/3052291681_icon.png" },
        mac_icons: { "3052291681": "iVBORw0KGgo=" },
      },
    });
    expect((await syncShortcutIcons()).applied).toBe(1);
    expect(ov.icon_data).toBe("iVBORw0KGgo=");
    expect(ov.icon_data_format).toBe("png");
    expect(apps.SetShortcutIcon).not.toHaveBeenCalled();
    expect(apps.RequestIconDataForApp).not.toHaveBeenCalled();
  });

  afterEach(() => {
    g.window = originalWindow;
  });

  it("pushes local PNG icons for non-Steam shortcuts missing icon_data on boot", async () => {
    const setIcon = vi.fn();
    const reqIcon = vi.fn();
    (window as unknown as Record<string, unknown>).SteamClient = {
      Apps: {
        SetShortcutIcon: setIcon,
        RequestIconDataForApp: reqIcon,
      },
    };
    const appMap = new Map([
      [4048050587, { appid: 4048050587, app_type: NON_STEAM, icon_data: "" }],
      [4061663864, { appid: 4061663864, app_type: NON_STEAM, icon_data: "already" }],
      [620, { appid: 620, app_type: 1, icon_data: "" }],
    ]);
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: appMap,
    };
    callMock.mockResolvedValue({
      success: true,
      error: null,
      data: {
        "4048050587": "/home/user/.local/share/Steam/userdata/1/config/grid/4048050587_icon.png",
        "4061663864": "/home/user/.local/share/Steam/userdata/1/config/grid/4061663864_icon.png",
        "620": "/home/user/.local/share/Steam/userdata/1/config/grid/620_icon.png",
      },
    });

    const res = await syncShortcutIcons({ force: false });

    expect(res).toEqual({ applied: 1, attempted: 1, supported: true });
    expect(setIcon).toHaveBeenCalledTimes(1);
    expect(setIcon).toHaveBeenCalledWith(
      4048050587,
      "/home/user/.local/share/Steam/userdata/1/config/grid/4048050587_icon.png",
    );
    expect(reqIcon).toHaveBeenCalledWith(4048050587);
  });

  it("refreshes every non-Steam shortcut icon when force=true (Replace all images)", async () => {
    const setIcon = vi.fn();
    (window as unknown as Record<string, unknown>).SteamClient = {
      Apps: { SetShortcutIcon: setIcon },
    };
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: new Map([
        [4048050587, { appid: 4048050587, app_type: NON_STEAM, icon_data: "old" }],
        [4061663864, { appid: 4061663864, app_type: NON_STEAM, icon_data: "" }],
      ]),
    };
    callMock.mockResolvedValue({
      success: true,
      error: null,
      data: {
        "4048050587": "/grid/4048050587_icon.png",
        "4061663864": "/grid/4061663864_icon.png",
      },
    });

    const res = await syncShortcutIcons({ force: true });

    expect(res).toEqual({ applied: 2, attempted: 2, supported: true });
    expect(setIcon).toHaveBeenCalledTimes(2);
  });

  it("returns supported=false cleanly when SteamClient.Apps.SetShortcutIcon is absent", async () => {
    (window as unknown as Record<string, unknown>).SteamClient = { Apps: {} };
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: new Map(),
    };

    const res = await syncShortcutIcons({ force: true });

    expect(res).toEqual({ applied: 0, attempted: 0, supported: false });
    expect(callMock).not.toHaveBeenCalled();
  });

  it("calls forceUpdate on mounted eAssetType=4 sidebar icon fibers once icon_data is populated", () => {
    const forceUpdate = vi.fn();
    const fakeImg = {
      __reactFiber$test: {
        return: {
          memoizedProps: {
            eAssetType: 4,
            app: {
              appid: 3986465771,
              app_type: NON_STEAM,
              icon_data: "iVBORw0KGgo=",
            },
          },
          stateNode: { forceUpdate },
        },
      },
    };
    (window as unknown as Record<string, unknown>).PLUGIN_LIST = {
      core: {
        mainWindow: {
          document: {
            querySelectorAll: () => [fakeImg],
          },
        },
      },
    };

    const refreshed = refreshMountedSidebarIcons(new Set([3986465771]));
    expect(refreshed).toBe(1);
    expect(forceUpdate).toHaveBeenCalledTimes(1);
  });

  it("skips SetShortcutIcon when shortcuts.vdf has newly added shortcuts not yet in Steam", async () => {
    const setIcon = vi.fn();
    (window as unknown as Record<string, unknown>).SteamClient = {
      Apps: { SetShortcutIcon: setIcon },
    };
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: new Map([[4048050587, { appid: 4048050587, app_type: NON_STEAM, icon_data: "" }]]),
    };
    callMock.mockResolvedValue({
      success: true,
      error: null,
      data: {
        icons: {
          "4048050587": "/grid/4048050587_icon.png",
          "3888281502": "/grid/3888281502_icon.png",
        },
        // 3888281502 (INNVENTURE) is on disk but not yet loaded into Steam.
        vdf_appids: ["4048050587", "3888281502"],
        vdf_unreadable: false,
      },
    });

    const res = await syncShortcutIcons({ force: true });

    expect(res).toEqual({ applied: 0, attempted: 0, supported: true });
    expect(setIcon).not.toHaveBeenCalled();
    // Must NOT permanently latch so boot hydration retries succeed once Steam loads shortcuts.
    expect(isShortcutsPendingRestart()).toBe(false);

    // Once Steam hydrates the missing shortcut into m_mapApps, the next pass succeeds.
    (
      window as unknown as {
        appStore: { m_mapApps: Map<number, Record<string, unknown>> };
      }
    ).appStore.m_mapApps.set(3888281502, {
      appid: 3888281502,
      app_type: NON_STEAM,
      icon_data: "",
    });
    const resAfterHydrate = await syncShortcutIcons({ force: false });
    expect(resAfterHydrate).toEqual({ applied: 2, attempted: 2, supported: true });
    expect(setIcon).toHaveBeenCalledTimes(2);
  });

  it("skips SetShortcutIcon once markShortcutsPendingRestart is latched", async () => {
    const setIcon = vi.fn();
    (window as unknown as Record<string, unknown>).SteamClient = {
      Apps: { SetShortcutIcon: setIcon },
    };
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: new Map([[4048050587, { appid: 4048050587, app_type: NON_STEAM, icon_data: "" }]]),
    };

    markShortcutsPendingRestart();
    const res = await syncShortcutIcons({ force: true });

    expect(res).toEqual({ applied: 0, attempted: 0, supported: true });
    expect(setIcon).not.toHaveBeenCalled();
    expect(callMock).not.toHaveBeenCalled();
  });

  it("applies icons normally when all vdf_appids are already loaded in Steam", async () => {
    const setIcon = vi.fn();
    (window as unknown as Record<string, unknown>).SteamClient = {
      Apps: { SetShortcutIcon: setIcon },
    };
    (window as unknown as Record<string, unknown>).appStore = {
      m_mapApps: new Map([[4048050587, { appid: 4048050587, app_type: NON_STEAM, icon_data: "" }]]),
    };
    callMock.mockResolvedValue({
      success: true,
      error: null,
      data: {
        icons: { "4048050587": "/grid/4048050587_icon.png" },
        vdf_appids: ["4048050587"],
        vdf_unreadable: false,
      },
    });

    const res = await syncShortcutIcons({ force: false });

    expect(res).toEqual({ applied: 1, attempted: 1, supported: true });
    expect(setIcon).toHaveBeenCalledTimes(1);
    expect(isShortcutsPendingRestart()).toBe(false);
  });
});
