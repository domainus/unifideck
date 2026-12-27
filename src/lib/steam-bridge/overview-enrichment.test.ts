// @vitest-environment jsdom
/**
 * Regression tests for the Home → "Recent Games" leak.
 *
 * Enrichment used to project each shortcut's `date_added_unix` into
 * `AppOverview.rt_purchased_time` so Steam's native "Date Added" sort
 * worked in our tabs. But Steam's Home shelf ranks by
 *   max(rt_last_time_locally_played, rt_purchased_time,
 *       installed ? rt_last_time_played_or_installed : 0)
 * over a pool that already contains every non-Steam shortcut, so a
 * freshly-synced (never-played) library floated straight to the top of
 * the shelf. `rt_purchased_time` must stay 0 for our shortcuts — while
 * every OTHER enrichment field still lands.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";

// The Decky runtime is peer-provided in the Steam webview and absent
// under vitest — stub the imports that pull it in.
vi.mock("@decky/api", () => ({ call: vi.fn() }));
vi.mock("../../api/useRPC", () => ({
  unwrapRpcEnvelope: (raw: unknown) =>
    raw && typeof raw === "object" && "success" in raw
      ? (raw as Record<string, unknown>).data
      : raw,
}));
vi.mock("../../api/event-bus-client", () => ({
  EventBusClient: { subscribe: vi.fn(() => () => {}) },
}));
vi.mock("../library-filters", () => ({
  unifideckGameCache: new Map(),
  loadUnifideckCache: vi.fn(() => Promise.resolve()),
  resolveAppIdFromStoreGame: vi.fn(() => null),
  UNIFIDECK_CACHE_UPDATED_EVENT: "unifideck-cache-updated",
}));
let mockPendingRestart = false;
vi.mock("./shortcut-icon-sync", () => ({
  isShortcutsPendingRestart: () => mockPendingRestart,
  syncShortcutIcons: vi.fn(() => Promise.resolve({ applied: 0, attempted: 0, supported: true })),
}));

import { call } from "@decky/api";
import { resolveAppIdFromStoreGame, unifideckGameCache } from "../library-filters";
import { loadFacets, __resetFacetsForTest } from "../library-facets";
import {
  enrichAllShortcuts,
  enrichPlaytime,
  startOverviewEnrichment,
  syncShortcutDisplayNames,
} from "./overview-enrichment";
import { setNewInLibraryEnabled } from "../new-in-library-setting";

const mockCall = call as unknown as ReturnType<typeof vi.fn>;

const NON_STEAM_APP_TYPE = 1073741824;
const APPID = 2780953100;
/** A shortcut Unifideck knows nothing about (user's own Firefox etc.). */
const FOREIGN_APPID = 3055621801;

const RELEASE = "21 Jun, 2022";
const RELEASE_UNIX = Math.floor(Date.parse(RELEASE) / 1000);

const RECORD = {
  steam_app_id: 1147860,
  metacritic: 81,
  release_date: RELEASE,
  recommendations_total: 41234,
  review_score: 8,
  review_percentage: 95,
  // The sync that first saw this game — the value that used to leak.
  date_added_unix: 1784412946,
  compat_category: 3,
  compat_status: "verified",
  compat_categories: { deck: 3, machine: 2, steamos: 2 },
  store_category: [2, 1],
  store_tag: [1, 23],
  protondb_tier: "platinum",
};

interface TestPerClientEntry {
  clientid: string;
  client_name?: string;
  display_status?: number;
  status_percentage?: number;
  is_available_on_current_platform?: boolean;
  installed?: boolean;
}

interface TestOverview {
  appid: number;
  app_type: number;
  display_name?: string;
  rt_purchased_time?: number;
  rt_recent_activity_time?: number;
  rt_last_time_played?: number;
  rt_last_time_played_or_installed?: number;
  minutes_playtime_forever?: number;
  metacritic_score?: number;
  rt_original_release_date?: number;
  rt_steam_release_date?: number;
  review_score_with_bombs?: number;
  review_percentage_with_bombs?: number;
  review_score_without_bombs?: number;
  review_percentage_without_bombs?: number;
  steam_hw_compat_category_packed?: number;
  m_setStoreCategories?: Set<number>;
  m_setStoreTags?: Set<number>;
  per_client_data?: TestPerClientEntry[];
  most_available_clientid?: string;
}

function makeOverview(appid: number, purchasedTime: number): TestOverview {
  return {
    appid,
    app_type: NON_STEAM_APP_TYPE,
    rt_purchased_time: purchasedTime,
    m_setStoreCategories: new Set<number>(),
    m_setStoreTags: new Set<number>(),
  };
}

function installAppStore(overviews: TestOverview[]): void {
  const map = new Map<number, TestOverview>();
  for (const ov of overviews) map.set(ov.appid, ov);
  (window as unknown as { appStore: unknown }).appStore = { m_mapApps: map };
}

describe("overview enrichment — rt_purchased_time", () => {
  beforeEach(() => {
    mockCall.mockReset();
    __resetFacetsForTest();
    setNewInLibraryEnabled(true);
    mockCall.mockResolvedValue({ success: true, data: { [APPID]: RECORD } });
  });

  it("projects incremental date_added_unix onto rt_purchased_time and rt_recent_activity_time when enabled", async () => {
    const ov = makeOverview(APPID, 0);
    installAppStore([ov]);

    await loadFacets(true);
    enrichAllShortcuts();

    expect(ov.rt_purchased_time).toBe(RECORD.date_added_unix);
    expect(ov.rt_recent_activity_time).toBe(RECORD.date_added_unix);
  });

  it("keeps baseline games (date_added_unix=0) at 0 so backlogs do not flood Recent Games", async () => {
    mockCall.mockResolvedValue({
      success: true,
      data: { [APPID]: { ...RECORD, date_added_unix: 0 } },
    });
    const ov = makeOverview(APPID, 1784412946);
    installAppStore([ov]);

    await loadFacets(true);
    enrichAllShortcuts();

    expect(ov.rt_purchased_time).toBe(0);
    expect(ov.rt_recent_activity_time).toBeUndefined();
  });

  it("scrubs rt_purchased_time and stamped rt_recent_activity_time back to 0 when New-to-Library toggle is disabled", async () => {
    const ov = makeOverview(APPID, 0);
    installAppStore([ov]);

    await loadFacets(true);
    enrichAllShortcuts();
    expect(ov.rt_purchased_time).toBe(RECORD.date_added_unix);
    expect(ov.rt_recent_activity_time).toBe(RECORD.date_added_unix);

    setNewInLibraryEnabled(false);
    enrichAllShortcuts();

    expect(ov.rt_purchased_time).toBe(0);
    expect(ov.rt_recent_activity_time).toBe(0);
  });

  it("does not stamp rt_recent_activity_time once a newly synced game has been played", async () => {
    const ov = {
      ...makeOverview(APPID, 0),
      rt_last_time_played_or_installed: 1798000000,
      rt_recent_activity_time: 1798000000,
    };
    installAppStore([ov]);

    await loadFacets(true);
    enrichAllShortcuts();

    expect(ov.rt_purchased_time).toBe(RECORD.date_added_unix);
    expect(ov.rt_recent_activity_time).toBe(1798000000);
  });

  it("still applies every other facet field", async () => {
    const ov = makeOverview(APPID, 0);
    installAppStore([ov]);

    await loadFacets(true);
    enrichAllShortcuts();

    expect(ov.metacritic_score).toBe(81);
    expect(ov.rt_original_release_date).toBe(RELEASE_UNIX);
    expect(ov.rt_steam_release_date).toBe(RELEASE_UNIX);
    expect(ov.review_score_with_bombs).toBe(8);
    expect(ov.review_percentage_with_bombs).toBe(95);
    // Steam reads this pair under the default review preference.
    expect(ov.review_score_without_bombs).toBe(8);
    expect(ov.review_percentage_without_bombs).toBe(95);
    // Each device's rating lands in its own 2-bit slot: deck at 0,
    // steamos at 4, machine at 6. Writing only the Deck's is what made
    // our shortcuts invisible to a Steam Machine's native filters.
    // deck=3 | steamos=2<<4 | machine=2<<6 === 0b10_10_0011
    expect(ov.steam_hw_compat_category_packed).toBe(0b10_10_0011);
    expect([...ov.m_setStoreCategories!]).toEqual([2, 1]);
    expect([...ov.m_setStoreTags!]).toEqual([1, 23]);
  });

  it("leaves shortcuts we don't own untouched", async () => {
    // No facet → not ours → we must not scrub the user's own data.
    const foreign = makeOverview(FOREIGN_APPID, 1747000000);
    installAppStore([foreign]);

    await loadFacets(true);
    enrichAllShortcuts();

    expect(foreign.rt_purchased_time).toBe(1747000000);
  });
});

describe("install-state enrichment", () => {
  beforeEach(() => {
    mockCall.mockReset();
    __resetFacetsForTest();
    unifideckGameCache.clear();
  });

  /** A Unifideck game we know the install state of but have no facet
   *  for yet; enrichment must still write its install state. */
  function cachedShortcut(isInstalled: boolean): TestOverview {
    unifideckGameCache.set(APPID, { store: "epic", isInstalled });
    const ov = makeOverview(APPID, 0);
    installAppStore([ov]);
    return ov;
  }

  it("writes installed shape: display_status 11, status_percentage 100", () => {
    const ov = cachedShortcut(true);

    enrichAllShortcuts();

    expect(ov.per_client_data).toHaveLength(1);
    expect(ov.per_client_data![0]).toMatchObject({
      clientid: "0",
      installed: true,
      display_status: 11,
      status_percentage: 100,
    });
  });

  it("writes not-installed shape: display_status 9, status_percentage absent", () => {
    const ov = cachedShortcut(false);
    ov.per_client_data = [
      {
        clientid: "0",
        installed: true,
        display_status: 11,
        status_percentage: 100,
      },
    ];

    enrichAllShortcuts();

    expect(ov.per_client_data[0]).toMatchObject({
      clientid: "0",
      installed: false,
      display_status: 9,
    });
    expect("status_percentage" in ov.per_client_data[0]).toBe(false);
  });

  it("is a no-op for non-shortcut app types", () => {
    const ov = cachedShortcut(true);
    ov.app_type = 1;

    enrichAllShortcuts();

    expect(ov.per_client_data).toBeUndefined();
  });

  it("leaves a running game's display_status alone", () => {
    // 4 = Running. Overwriting it with 11 hid our Resume/Stop pair and
    // let a second Play click call RunGame again.
    const ov = cachedShortcut(true);
    ov.per_client_data = [{ clientid: "0", installed: true, display_status: 4 }];

    enrichAllShortcuts();

    expect(ov.per_client_data[0]).toMatchObject({
      installed: true,
      display_status: 4,
    });
  });

  it("leaves a launching game's display_status alone", () => {
    const ov = cachedShortcut(true);
    ov.per_client_data = [{ clientid: "0", installed: true, display_status: 1 }];

    enrichAllShortcuts();

    expect(ov.per_client_data[0].display_status).toBe(1);
  });

  it("writes facet fields and install state together", async () => {
    mockCall.mockResolvedValue({ success: true, data: { [APPID]: RECORD } });
    await loadFacets(true);
    const ov = cachedShortcut(true);

    enrichAllShortcuts();

    expect(ov.metacritic_score).toBe(81);
    expect(ov.per_client_data![0]).toMatchObject({
      installed: true,
      display_status: 11,
    });
  });

  it("skips the install-state write when there is no cache entry", async () => {
    mockCall.mockResolvedValue({ success: true, data: { [APPID]: RECORD } });
    await loadFacets(true);
    const ov = makeOverview(APPID, 0);
    installAppStore([ov]);

    enrichAllShortcuts();

    expect(ov.metacritic_score).toBe(81);
    expect(ov.per_client_data).toBeUndefined();
  });

  it("the m_mapApps.set patch keeps Steam's live status", async () => {
    // Steam's overview loop runs InitFromProto → m_mapApps.set → reads
    // display_status for ScopeRunningApps, so our patch runs in between.
    mockCall.mockResolvedValue({ success: true, data: {} });
    cachedShortcut(true);
    const map = (
      window as unknown as {
        appStore: { m_mapApps: Map<number, TestOverview> & Record<string, unknown> };
      }
    ).appStore.m_mapApps;
    const stop = startOverviewEnrichment();
    await vi.waitFor(() => expect(map.__unifideckOriginalSet).toBeDefined());

    const launching = makeOverview(APPID, 0);
    launching.per_client_data = [{ clientid: "0", installed: true, display_status: 1 }];
    map.set(APPID, launching);
    expect(launching.per_client_data[0].display_status).toBe(1);

    // The patch is live: an at-rest status is still corrected.
    unifideckGameCache.set(APPID, { store: "epic", isInstalled: false });
    const idle = makeOverview(APPID, 0);
    idle.per_client_data = [{ clientid: "0", installed: true, display_status: 11 }];
    map.set(APPID, idle);
    expect(idle.per_client_data[0]).toMatchObject({
      installed: false,
      display_status: 9,
    });

    stop();
  });

  it("defers background enrichment until idle and cancels it on unload", async () => {
    mockCall.mockResolvedValue({ success: true, data: {} });
    cachedShortcut(true);
    const idle = vi.fn(() => 7);
    const cancel = vi.fn();
    vi.stubGlobal("requestIdleCallback", idle);
    vi.stubGlobal("cancelIdleCallback", cancel);
    const stop = startOverviewEnrichment();
    try {
      await vi.waitFor(() => expect(idle).toHaveBeenCalledOnce());
      expect(mockCall).not.toHaveBeenCalledWith("get_all_playtimes");
    } finally {
      stop();
      vi.unstubAllGlobals();
    }
    expect(cancel).toHaveBeenCalledWith(7);
  });

  it("keeps waiting past 15s when Desktop Steam login populates appStore late", async () => {
    vi.useFakeTimers();
    try {
      mockCall.mockResolvedValue({ success: true, data: { [APPID]: RECORD } });
      await loadFacets(true);
      const map = new Map<number, TestOverview>();
      (window as unknown as Record<string, unknown>).appStore = {
        m_mapApps: map,
      };
      const stop = startOverviewEnrichment();

      // Simulate Desktop Steam staying on the login screen for 22 seconds.
      await vi.advanceTimersByTimeAsync(22_000);
      expect(map.size).toBe(0);

      // Login finishes and AppStore loads shortcuts at t=22s.
      const ov = makeOverview(APPID, 0);
      map.set(APPID, ov);
      await vi.advanceTimersByTimeAsync(1_500);

      expect(ov.metacritic_score).toBe(81);
      stop();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("overview enrichment — playtime from Unifideck playtime.db", () => {
  beforeEach(() => {
    mockCall.mockReset();
    unifideckGameCache.clear();
  });

  it("populates minutes_playtime_forever and rt_last_time_played from get_all_playtimes even when Steam reports 0", async () => {
    const ov = {
      ...makeOverview(APPID, 0),
      minutes_playtime_forever: 0,
      rt_last_time_played: 0,
      TriggerChange: vi.fn(),
    };
    installAppStore([ov]);
    (window as unknown as { SteamClient?: unknown }).SteamClient = {
      Apps: {
        GetPlaytime: vi.fn().mockResolvedValue({
          nPlaytimeForever: 0,
          rtLastTimePlayed: 0,
        }),
      },
    };
    mockCall.mockResolvedValue({
      success: true,
      data: [
        {
          store: "dlsite",
          game_id: "RJ115697",
          app_id: APPID,
          total_seconds: 49,
          store_total_secs: null,
          last_played: "2026-12-20T22:56:51.841088Z",
        },
      ],
    });

    await enrichPlaytime();

    expect(ov.minutes_playtime_forever).toBe(1);
    expect(ov.rt_last_time_played).toBe(1797807411);
    expect(ov.TriggerChange).toHaveBeenCalledTimes(1);
    delete (window as unknown as { SteamClient?: unknown }).SteamClient;
  });

  it("resolves peer-only cross-device playtimes with null app_id via store:game_id", async () => {
    const ov = {
      ...makeOverview(APPID, 0),
      minutes_playtime_forever: 0,
      rt_last_time_played: 0,
      TriggerChange: vi.fn(),
    };
    installAppStore([ov]);
    vi.mocked(resolveAppIdFromStoreGame).mockReturnValueOnce(APPID);
    (window as unknown as { SteamClient?: unknown }).SteamClient = {
      Apps: {
        GetPlaytime: vi.fn().mockResolvedValue({
          nPlaytimeForever: 0,
          rtLastTimePlayed: 0,
        }),
      },
    };
    mockCall.mockResolvedValue({
      success: true,
      data: [
        {
          store: "dlsite",
          game_id: "RJ259845",
          app_id: null,
          total_seconds: 3600,
          store_total_secs: 600,
          last_played: "2026-12-26T10:00:00.000000Z",
        },
      ],
    });

    await enrichPlaytime();

    expect(ov.minutes_playtime_forever).toBe(60);
    expect(ov.rt_last_time_played).toBe(1798279200);
    expect(ov.TriggerChange).toHaveBeenCalledTimes(1);
    delete (window as unknown as { SteamClient?: unknown }).SteamClient;
  });
});

describe("overview enrichment — live shortcut title sync via SetShortcutName", () => {
  beforeEach(() => {
    unifideckGameCache.clear();
    mockPendingRestart = false;
  });

  it("calls SteamClient.Apps.SetShortcutName bound to SteamClient.Apps when live display_name matches originalTitle, preserving manual renames", () => {
    const calls: [number, string][] = [];
    const appsApi = {
      SetShortcutName(this: unknown, appId: number, name: string) {
        if (this !== appsApi) throw new TypeError("Illegal invocation");
        calls.push([appId, name]);
      },
    };
    (window as unknown as { SteamClient?: unknown }).SteamClient = {
      Apps: appsApi,
    };
    const translated = { ...makeOverview(APPID, 0), display_name: "天下乱RPG" };
    const promoStripped = {
      ...makeOverview(APPID + 2, 0),
      display_name: "いもおか 〜母性ロリハーレムADV〜",
    };
    const manual = { ...makeOverview(APPID + 1, 0), display_name: "My Custom Title" };
    installAppStore([translated, promoStripped, manual]);
    unifideckGameCache.set(APPID, {
      store: "selfhosted",
      isInstalled: true,
      title: "Tenka Ran RPG",
      originalTitle: "天下乱RPG",
    });
    unifideckGameCache.set(APPID + 2, {
      store: "dlsite",
      isInstalled: false,
      title: "Imooka",
      originalTitle: "【DLsiteアワード2022受賞作】 いもおか 〜母性ロリハーレムADV〜",
    });
    unifideckGameCache.set(APPID + 1, {
      store: "selfhosted",
      isInstalled: false,
      title: "Demon King Rance",
      originalTitle: "鬼畜王ランス",
    });

    expect(syncShortcutDisplayNames()).toBe(2);
    expect(calls).toEqual([
      [APPID, "Tenka Ran RPG"],
      [APPID + 2, "Imooka"],
    ]);
    delete (window as unknown as { SteamClient?: unknown }).SteamClient;
  });

  it("skips SetShortcutName when shortcutsPendingRestart is latched (prevents VDF clobber)", () => {
    const setShortcutName = vi.fn();
    (window as unknown as { SteamClient?: unknown }).SteamClient = {
      Apps: { SetShortcutName: setShortcutName },
    };
    mockPendingRestart = true;
    installAppStore([{ ...makeOverview(APPID, 0), display_name: "天下乱RPG" }]);
    unifideckGameCache.set(APPID, {
      store: "selfhosted",
      isInstalled: true,
      title: "Tenka Ran RPG",
      originalTitle: "天下乱RPG",
    });

    expect(syncShortcutDisplayNames(true)).toBe(0);
    expect(setShortcutName).not.toHaveBeenCalled();
    delete (window as unknown as { SteamClient?: unknown }).SteamClient;
  });
});
