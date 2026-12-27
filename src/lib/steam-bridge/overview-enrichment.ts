/**
 * Overview enrichment — make Steam's NATIVE library Sort menu and
 * Library Filters work for non-Steam (Unifideck) shortcuts.
 *
 * Our custom tabs render through Steam's own grid, which sorts and
 * filters purely on `AppOverview` field values. Spoofed shortcuts have
 * those empty, so this module writes them from:
 *  - per-shortcut `FacetRecord`s (`library-facets`) — metacritic,
 *    deck-compat, store categories/tags, release date, reviews.
 *    NOT date-added: see `applyFacet` — writing it into
 *    `rt_purchased_time` hijacked Steam's Home "Recent Games" shelf;
 *  - Steam's own playtime store (`SteamClient.Apps.GetPlaytime`); and
 *  - the backend `get_game_size_bytes` RPC (on-disk size, installed).
 *
 * PERSISTENCE: Steam re-creates/re-sets a shortcut's `AppOverview`
 * (e.g. after closing its details page), which WIPES any fields we
 * wrote — the game then drops out of Great-on-Deck and loses its
 * metacritic. So, like SDH-PlayTime, we patch `appStore.m_mapApps.set`
 * to re-apply our enrichment on every overview write, and cache the
 * async-sourced values (playtime, size) so the patch can re-apply them
 * synchronously.
 *
 * Write mechanisms (verified live via CEF — plan Phase-0):
 *  - plain writable fields → assign (metacritic, rt_* dates, reviews,
 *    playtime, size);
 *  - `store_category` getter → mutate `m_setStoreCategories` (Players);
 *  - per-device compat getters → write
 *    `steam_hw_compat_category_packed` (see `compat-packed.ts`).
 */
import { call } from "@decky/api";
import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { EventBusClient } from "../../api/event-bus-client";
import { Events } from "../../types/events";
import {
  loadUnifideckCache,
  resolveAppIdFromStoreGame,
  UNIFIDECK_CACHE_UPDATED_EVENT,
  unifideckGameCache,
} from "../library-filters";
import { toUnsignedAppId } from "./appid";
import { getFacet, loadFacets, type FacetRecord } from "../library-facets";
import { packCompat } from "./compat-packed";
import {
  onGameSizeInvalidated,
  registerGameSizeCache,
} from "../game-size-cache";
import { desktopMainWindow } from "./kit/navigation";
import {
  isShortcutsPendingRestart,
  syncShortcutIcons,
} from "./shortcut-icon-sync";
import {
  isNewInLibraryEnabled,
  NEW_IN_LIBRARY_ENABLED_EVENT,
} from "../new-in-library-setting";

interface EnrichablePerClientData {
  clientid: string;
  client_name?: string;
  display_status?: number;
  status_percentage?: number;
  is_available_on_current_platform?: boolean;
  installed?: boolean;
}

interface EnrichableOverview {
  appid: number;
  app_type: number;
  display_name?: string;
  icon_data?: string | null;
  metacritic_score?: number;
  rt_original_release_date?: number;
  rt_steam_release_date?: number;
  rt_purchased_time?: number;
  rt_recent_activity_time?: number;
  review_score_with_bombs?: number;
  review_percentage_with_bombs?: number;
  review_score_without_bombs?: number;
  review_percentage_without_bombs?: number;
  steam_hw_compat_category_packed?: number;
  minutes_playtime_forever?: number;
  rt_last_time_played?: number;
  rt_last_time_played_or_installed?: number;
  size_on_disk?: number;
  m_setStoreCategories?: Set<number>;
  m_setStoreTags?: Set<number>;
  per_client_data?: EnrichablePerClientData[];
  most_available_clientid?: string;
  TriggerChange?: () => void;
}

type AppMap = Map<number, EnrichableOverview> & {
  __unifideckOriginalSet?: Map<number, EnrichableOverview>["set"];
};

interface AppStoreLike {
  GetAppOverviewByAppID?: (id: number) => EnrichableOverview | null;
  m_mapApps?: AppMap;
}

interface AppsApiLike {
  GetPlaytime?: (
    appId: number,
  ) => Promise<{ nPlaytimeForever?: number; rtLastTimePlayed?: number } | null>;
  SetShortcutName?: (appId: number, name: string) => void;
}

const NON_STEAM_APP_TYPE = 1073741824;

// Async-sourced values cached so the m_mapApps.set patch can re-apply
// them synchronously when Steam re-sets an overview.
const playtimeByAppId = new Map<number, { mins: number; last: number }>();
const recentActivityStampedByAppId = new Map<number, number>();
const sizeByAppId = new Map<number, number>();
const sizeFetched = new Set<number>();

// `sizeFetched` makes each app measurable at most once per Steam session,
// which is right for a polite background trickle and wrong the moment a
// game's bytes actually change. Clearing the LATCH as well as the value is
// what matters here: `enrichSizes` short-circuits on it, so dropping only
// the number would leave `size_on_disk` permanently unset instead of stale.
registerGameSizeCache((appId) => {
  sizeByAppId.delete(appId);
  sizeFetched.delete(appId);
});

function getAppStore(): AppStoreLike | null {
  return (window as unknown as { appStore?: AppStoreLike }).appStore ?? null;
}

function getAppsApi(): AppsApiLike | null {
  return (
    (window as unknown as { SteamClient?: { Apps?: AppsApiLike } }).SteamClient
      ?.Apps ?? null
  );
}

function forEachShortcutOverview(cb: (ov: EnrichableOverview) => void): void {
  const map = getAppStore()?.m_mapApps;
  if (!map) return;
  for (const ov of map.values()) {
    if (ov && ov.app_type === NON_STEAM_APP_TYPE) cb(ov);
  }
}

/** "21 Jun, 2022" → unix seconds, or 0 when unparseable. */
function releaseUnix(dateStr: string): number {
  if (!dateStr) return 0;
  const ms = Date.parse(dateStr);
  return Number.isNaN(ms) ? 0 : Math.floor(ms / 1000);
}

/** Reconcile a MobX-backed id set to exactly `ids` (clear + add). Safe
 *  because we only call this on non-Steam shortcuts, whose sets Steam
 *  itself never populates. */
function setIds(target: Set<number> | undefined, ids: number[]): void {
  if (!target || typeof target.add !== "function") return;
  try {
    target.clear();
    for (const id of ids) target.add(id);
  } catch {
    /* not a real Set on this Steam build — skip */
  }
}

function applyFacet(ov: EnrichableOverview, facet: FacetRecord): void {
  if (typeof facet.metacritic === "number")
    ov.metacritic_score = facet.metacritic;
  const rel = releaseUnix(facet.release_date);
  if (rel > 0) {
    ov.rt_original_release_date = rel;
    ov.rt_steam_release_date = rel;
  }
  // Steam's Home "Recent Games" shelf ranks candidates by
  //   max(rt_last_time_locally_played, rt_purchased_time,
  //       installed ? rt_last_time_played_or_installed : 0)
  // while Steam's blue "NEW TO LIBRARY" banner (`AppOverview.BIsNewToLibrary()`)
  // checks `!rt_last_time_played_or_installed && rt_recent_activity_time > now - 30d`.
  // The backend records `date_added_unix > 0` ONLY for genuinely newly synced
  // games (leaving migrated / large initial backlogs at 0), so projecting it
  // onto both fields floats new additions to the top with the native blue
  // ribbon until played. Disabling the setting immediately scrubs both back.
  const targetPurchased =
    isNewInLibraryEnabled() &&
    typeof facet.date_added_unix === "number" &&
    facet.date_added_unix > 0
      ? facet.date_added_unix
      : 0;
  let recencyChanged = false;
  if ((ov.rt_purchased_time ?? 0) !== targetPurchased) {
    ov.rt_purchased_time = targetPurchased;
    recencyChanged = true;
  }
  const cachedPt = playtimeByAppId.get(ov.appid);
  const hasPlayed =
    (ov.rt_last_time_played_or_installed ?? 0) > 0 ||
    (ov.rt_last_time_played ?? 0) > 0 ||
    (ov.minutes_playtime_forever ?? 0) > 0 ||
    (cachedPt?.last ?? 0) > 0 ||
    (cachedPt?.mins ?? 0) > 0;
  if (targetPurchased > 0 && !hasPlayed) {
    const nextActivity = Math.max(
      ov.rt_recent_activity_time ?? 0,
      targetPurchased,
    );
    if ((ov.rt_recent_activity_time ?? 0) !== nextActivity) {
      ov.rt_recent_activity_time = nextActivity;
      recencyChanged = true;
    }
    recentActivityStampedByAppId.set(ov.appid, nextActivity);
  } else {
    const stamped = recentActivityStampedByAppId.get(ov.appid);
    if (stamped !== undefined) {
      if (ov.rt_recent_activity_time === stamped) {
        ov.rt_recent_activity_time = Math.max(
          ov.rt_last_time_played_or_installed ?? 0,
          ov.rt_last_time_played ?? 0,
          cachedPt?.last ?? 0,
        );
        recencyChanged = true;
      }
      recentActivityStampedByAppId.delete(ov.appid);
    }
  }
  if (recencyChanged) {
    try {
      ov.TriggerChange?.();
    } catch {
      /* ignore */
    }
  }
  // Steam's `review_score` / `review_percentage` getters read the
  // `_with_bombs` pair only when the user's store review preference is
  // "include all"; the default and "exclude" read `_without_bombs`.
  // We have one summary per game, so fill both pairs or the sort shows
  // "No review score" for most users.
  if (typeof facet.review_score === "number") {
    ov.review_score_with_bombs = facet.review_score;
    ov.review_score_without_bombs = facet.review_score;
  }
  if (typeof facet.review_percentage === "number") {
    ov.review_percentage_with_bombs = facet.review_percentage;
    ov.review_percentage_without_bombs = facet.review_percentage;
  }
  // Write EVERY track we know, not just the Deck's. Steam picks the
  // field to read from the device it is running on, so a Machine reads
  // bits 6-7 — which we never used to set, making our shortcuts
  // invisible to its native filters and badges.
  if (facet.compat_categories) {
    ov.steam_hw_compat_category_packed = packCompat(
      ov.steam_hw_compat_category_packed ?? 0,
      facet.compat_categories,
    );
  }
  setIds(ov.m_setStoreCategories, facet.store_category);
  setIds(ov.m_setStoreTags, facet.store_tag);
}

// Steam's two at-rest display states: ReadyToInstall, ReadyToLaunch.
const RESTING_DISPLAY_STATUS = new Set([9, 11]);

/** Shape Steam itself uses: installed → display_status 11 /
 *  status_percentage 100; not installed → display_status 9 /
 *  status_percentage absent. `installed` drives the getter;
 *  `display_status` drives the renderer's DOM class.
 *
 *  Only an at-rest `display_status` is rewritten. The same field
 *  carries Steam's live states (1 launching, 4 running, 36
 *  terminating), which our Resume/Stop button (`useAppRunning`),
 *  the launchers' double-launch guard (`isShortcutAppRunning`) and
 *  Steam's own `ScopeRunningApps` check all read. Steam reads it
 *  right after `m_mapApps.set`, so after our set patch has run.
 *  Steam writes 11 back itself when the game exits. */
function applyPerClientDataShape(
  entry: EnrichablePerClientData,
  isInstalled: boolean,
): void {
  entry.installed = isInstalled;
  const status = entry.display_status;
  if (typeof status === "number" && !RESTING_DISPLAY_STATUS.has(status)) {
    return;
  }
  if (isInstalled) {
    entry.display_status = 11;
    entry.status_percentage = 100;
  } else {
    entry.display_status = 9;
    delete entry.status_percentage;
  }
}

/** Set the local (`clientid==="0"`) per_client_data entry's install
 *  state. Defensively also writes whatever `most_available_clientid`
 *  resolves to in case it differs. */
function applyInstalledState(
  ov: EnrichableOverview,
  isInstalled: boolean,
): void {
  if (!ov.per_client_data) ov.per_client_data = [];

  let localEntry = ov.per_client_data.find((e) => e.clientid === "0");
  if (!localEntry) {
    localEntry = {
      clientid: "0",
      client_name: "",
      is_available_on_current_platform: true,
    };
    ov.per_client_data.push(localEntry);
  }
  applyPerClientDataShape(localEntry, isInstalled);

  // Defensive dual-write in case most_available_clientid differs from "0".
  if (ov.most_available_clientid && ov.most_available_clientid !== "0") {
    let mostAvailEntry = ov.per_client_data.find(
      (e) => e.clientid === ov.most_available_clientid,
    );
    if (!mostAvailEntry) {
      mostAvailEntry = {
        clientid: ov.most_available_clientid,
        client_name: "",
        is_available_on_current_platform: true,
      };
      ov.per_client_data.push(mostAvailEntry);
    }
    applyPerClientDataShape(mostAvailEntry, isInstalled);
  }
}

/** Apply EVERYTHING we know for one shortcut overview (facet + cached
 *  playtime + cached size). Cheap and idempotent; used by the bulk
 *  passes AND the m_mapApps.set patch. */
function applyEnrichment(ov: EnrichableOverview): void {
  if (!ov || ov.app_type !== NON_STEAM_APP_TYPE) return;
  const facet = getFacet(ov.appid);
  if (facet) applyFacet(ov, facet);
  const pt = playtimeByAppId.get(ov.appid);
  if (pt) {
    if (pt.mins > 0) ov.minutes_playtime_forever = pt.mins;
    if (pt.last > 0) {
      ov.rt_last_time_played = pt.last;
      if ((ov.rt_last_time_played_or_installed ?? 0) < pt.last) {
        ov.rt_last_time_played_or_installed = pt.last;
      }
    }
  }
  const sz = sizeByAppId.get(ov.appid);
  if (typeof sz === "number" && sz > 0) ov.size_on_disk = sz;
  // Also correct install state.
  const cacheEntry = unifideckGameCache.get(ov.appid);
  if (cacheEntry) {
    applyInstalledState(ov, cacheEntry.isInstalled);
  }
}

/** Re-apply enrichment to every shortcut overview currently in the map.
 *  A game with no facet yet still needs its install state, so being in
 *  `unifideckGameCache` is enough; shortcuts that are neither (the
 *  user's own) are left alone. Runs on `unifideck-game-state-changed`,
 *  which is how an install/uninstall reaches the live overview. */
/**
 * Push translated (or restored original) shortcut titles directly into Steam's
 * live in-memory shortcut table via `SteamClient.Apps.SetShortcutName`.
 *
 * Steam holds `shortcuts.vdf` in memory and flushes it back to disk on state
 * changes or shutdown, which otherwise overwrites disk-only title updates.
 * Calling `SetShortcutName` updates the Steam UI immediately (no restart
 * required) and lets Steam persist the new title itself.
 *
 * When `syncAll` is false (default), only shortcuts whose live `display_name`
 * still matches `entry.originalTitle` are updated — preserving manual user
 * renames. When `syncAll` is true (explicit language toggle in Settings),
 * every mismatched Unifideck shortcut is synced.
 */
const PROMO_BRACKET_RE = /^\s*(?:【[^】]{1,48}】\s*)+/;

function matchesOriginalTitle(
  current: string,
  originalTitle?: string,
): boolean {
  if (typeof originalTitle !== "string" || originalTitle.length === 0) {
    return false;
  }
  if (current === originalTitle) return true;
  const stripped = originalTitle.replace(PROMO_BRACKET_RE, "").trim();
  return stripped.length > 0 && current === stripped;
}

export function syncShortcutDisplayNames(syncAll = false): number {
  if (isShortcutsPendingRestart()) return 0;
  const apps = getAppsApi();
  if (typeof apps?.SetShortcutName !== "function") return 0;
  let renamed = 0;
  forEachShortcutOverview((ov) => {
    const entry = unifideckGameCache.get(ov.appid);
    if (!entry?.title) return;
    const current = ov.display_name ?? "";
    if (!current || current === entry.title) return;
    const isUntranslatedOriginal = matchesOriginalTitle(
      current,
      entry.originalTitle,
    );
    if (!syncAll && !isUntranslatedOriginal) return;
    try {
      // Must be invoked as a method on `apps` — detaching a native SteamClient
      // binding throws `TypeError: Illegal invocation` in CEF.
      apps.SetShortcutName?.(ov.appid, entry.title);
      renamed++;
    } catch {
      /* SteamClient unavailable on this surface */
    }
  });
  if (renamed > 0) {
    console.log(
      `[Unifideck] Updated ${renamed} live Steam shortcut title(s) via SetShortcutName`,
    );
  }
  return renamed;
}

export function enrichAllShortcuts(): void {
  let count = 0;
  forEachShortcutOverview((ov) => {
    if (getFacet(ov.appid) || unifideckGameCache.has(ov.appid)) {
      applyEnrichment(ov);
      count++;
    }
  });
  syncShortcutDisplayNames();
  if (count > 0) {
    console.log(`[Unifideck] Enriched ${count} shortcut overviews`);
  }
}

/**
 * Pull each shortcut's playtime from Steam's own store (`GetPlaytime`)
 * — the overview's `minutes_playtime_forever` is 0 for shortcuts, but
 * Steam tracks the real value separately. Cache it (for the set-patch)
 * and write it onto the live overview.
 */
let playtimeInFlight: Promise<void> | null = null;

interface BackendPlaytimeRow {
  store?: string;
  game_id?: string;
  app_id?: number | null;
  total_seconds?: number | null;
  store_total_secs?: number | null;
  last_played?: string | null;
}

async function fetchBackendPlaytimes(): Promise<
  Map<number, { mins: number; last: number }>
> {
  const byAppId = new Map<number, { mins: number; last: number }>();
  try {
    const raw = await call<[], unknown>(rpcRoutes.getAllPlaytimes);
    const rows = unwrapRpcEnvelope<unknown>(raw, {
      route: rpcRoutes.getAllPlaytimes,
      throwing: false,
    });
    if (!Array.isArray(rows)) return byAppId;
    for (const row of rows as BackendPlaytimeRow[]) {
      const resolved =
        typeof row.app_id === "number" && row.app_id !== 0
          ? toUnsignedAppId(row.app_id)
          : row.store && row.game_id
          ? resolveAppIdFromStoreGame(row.store, row.game_id)
          : null;
      if (resolved == null) continue;
      const appId = toUnsignedAppId(resolved);
      const secs = Math.max(
        Number(row.store_total_secs ?? 0) || 0,
        Number(row.total_seconds ?? 0) || 0,
      );
      const mins = secs > 0 ? Math.max(1, Math.round(secs / 60)) : 0;
      const parsedLast =
        typeof row.last_played === "string" && row.last_played
          ? Date.parse(row.last_played)
          : NaN;
      const last = Number.isNaN(parsedLast) ? 0 : Math.floor(parsedLast / 1000);
      if (mins > 0 || last > 0) {
        const prev = byAppId.get(appId);
        byAppId.set(appId, {
          mins: Math.max(prev?.mins ?? 0, mins),
          last: Math.max(prev?.last ?? 0, last),
        });
      }
    }
  } catch {
    /* best-effort — Steam's GetPlaytime fallback still runs */
  }
  return byAppId;
}

export async function enrichPlaytime(): Promise<void> {
  if (playtimeInFlight) return playtimeInFlight;
  const apps = getAppsApi();
  playtimeInFlight = (async () => {
    const backendByApp = await fetchBackendPlaytimes();
    const overviews: EnrichableOverview[] = [];
    forEachShortcutOverview((ov) => overviews.push(ov));
    let count = 0;
    const CHUNK = 25;
    for (let i = 0; i < overviews.length; i += CHUNK) {
      await Promise.all(
        overviews.slice(i, i + CHUNK).map(async (ov) => {
          let steamMins = 0;
          let steamLast = 0;
          if (apps?.GetPlaytime) {
            try {
              const r = await apps.GetPlaytime(ov.appid);
              if (r) {
                steamMins =
                  typeof r.nPlaytimeForever === "number"
                    ? r.nPlaytimeForever
                    : 0;
                steamLast =
                  typeof r.rtLastTimePlayed === "number"
                    ? r.rtLastTimePlayed
                    : 0;
              }
            } catch {
              /* skip Steam playtime lookup for this app */
            }
          }
          const backend = backendByApp.get(toUnsignedAppId(ov.appid));
          const mins = Math.max(steamMins, backend?.mins ?? 0);
          const last = Math.max(steamLast, backend?.last ?? 0);
          if (mins > 0 || last > 0) {
            playtimeByAppId.set(ov.appid, { mins, last });
            let changed = false;
            if (mins > 0 && ov.minutes_playtime_forever !== mins) {
              ov.minutes_playtime_forever = mins;
              changed = true;
            }
            if (last > 0 && ov.rt_last_time_played !== last) {
              ov.rt_last_time_played = last;
              changed = true;
            }
            if (last > 0 && (ov.rt_last_time_played_or_installed ?? 0) < last) {
              ov.rt_last_time_played_or_installed = last;
              changed = true;
            }
            const stamped = recentActivityStampedByAppId.get(ov.appid);
            if (stamped !== undefined && (mins > 0 || last > 0)) {
              if (ov.rt_recent_activity_time === stamped) {
                ov.rt_recent_activity_time = last;
                changed = true;
              }
              recentActivityStampedByAppId.delete(ov.appid);
            }
            if (changed) {
              try {
                ov.TriggerChange?.();
              } catch {
                /* ignore */
              }
            }
            count++;
          }
        }),
      );
    }
    if (count > 0) {
      console.log(`[Unifideck] Enriched playtime for ${count} shortcuts`);
      try {
        window.dispatchEvent(new Event("se-played-overviews"));
        const mainWin = desktopMainWindow() as {
          BrowserWindow?: { dispatchEvent?: (e: Event) => boolean };
        } | null;
        mainWin?.BrowserWindow?.dispatchEvent?.(
          new Event("se-played-overviews"),
        );
      } catch {
        /* ignore if Steam-Enhanced is not active */
      }
    }
  })().finally(() => {
    playtimeInFlight = null;
  });
  return playtimeInFlight;
}

/**
 * Populate `size_on_disk` for INSTALLED shortcuts via the backend
 * `get_game_size_bytes` RPC. The RPC can shell out, so this is a
 * polite one-shot background trickle (each game fetched at most once
 * per session; results cached for the set-patch).
 */
export async function enrichSizes(): Promise<void> {
  const targets: EnrichableOverview[] = [];
  forEachShortcutOverview((ov) => {
    if (sizeFetched.has(ov.appid)) return;
    if (!unifideckGameCache.get(ov.appid)?.isInstalled) return;
    targets.push(ov);
  });
  for (const ov of targets) {
    sizeFetched.add(ov.appid);
    try {
      const raw = await call<[number], unknown>(
        rpcRoutes.getGameSizeBytes,
        ov.appid,
      );
      const bytes = unwrapRpcEnvelope<number>(raw, {
        route: rpcRoutes.getGameSizeBytes,
      });
      if (typeof bytes === "number" && bytes > 0) {
        sizeByAppId.set(ov.appid, bytes);
        ov.size_on_disk = bytes;
      }
    } catch {
      /* leave size unset for this game */
    }
    await new Promise((r) => setTimeout(r, 120));
  }
}

/**
 * Patch `appStore.m_mapApps.set` so our enrichment is re-applied every
 * time Steam writes a shortcut's overview — otherwise closing a game's
 * details page (which re-sets the overview) wipes our fields and the
 * game drops out of Great-on-Deck / loses its metacritic. Mirrors
 * SDH-PlayTime's `steamPlayTimePatches`. Returns a disposer.
 */
function patchAppMapSet(
  onShortcutAdded?: (ov: EnrichableOverview) => void,
): () => void {
  const map = getAppStore()?.m_mapApps;
  if (!map || typeof map.set !== "function" || map.__unifideckOriginalSet) {
    return () => {};
  }
  const originalSet = map.set.bind(map) as Map<
    number,
    EnrichableOverview
  >["set"];
  map.__unifideckOriginalSet = originalSet;
  map.set = (appId: number, overview: EnrichableOverview) => {
    try {
      applyEnrichment(overview);
      if (overview && overview.app_type === NON_STEAM_APP_TYPE) {
        onShortcutAdded?.(overview);
      }
    } catch {
      /* never break Steam's own write path */
    }
    return originalSet(appId, overview);
  };
  return () => {
    if (map.__unifideckOriginalSet) {
      map.set = map.__unifideckOriginalSet;
      delete map.__unifideckOriginalSet;
    }
  };
}

let started = false;

/**
 * Boot entry — load facets, enrich, install the persistence patch, and
 * keep overviews fresh. Invoked from `definePlugin` (boot), NOT the QAM
 * panel, so the native Sort/Filters work in Gaming Mode.
 */
export function startOverviewEnrichment(): () => void {
  if (started) return () => {};
  started = true;

  let unpatchMap: () => void = () => {};
  let readyTimer: ReturnType<typeof setTimeout> | undefined;
  let iconSyncTimer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let refreshTimer: ReturnType<typeof setTimeout> | undefined;
  let playtimeTimer: ReturnType<typeof setTimeout> | undefined;
  let cancelIdle = () => {};

  const scheduleIconSync = (delayMs = 800): void => {
    if (stopped) return;
    clearTimeout(iconSyncTimer);
    iconSyncTimer = setTimeout(() => {
      if (!stopped) void syncShortcutIcons({ force: false });
    }, delayMs);
  };

  const run = (): void => {
    if (stopped) return;
    enrichAllShortcuts();
    cancelIdle();
    const background = () => {
      if (stopped) return;
      void enrichPlaytime();
      void enrichSizes();
      scheduleIconSync();
    };
    if (window.requestIdleCallback && window.cancelIdleCallback) {
      const id = window.requestIdleCallback(background, { timeout: 5000 });
      cancelIdle = () => window.cancelIdleCallback(id);
    } else {
      const timer = setTimeout(background, 1000);
      cancelIdle = () => clearTimeout(timer);
    }
  };

  const hasShortcutOverviews = (): boolean => {
    let found = false;
    forEachShortcutOverview(() => {
      found = true;
    });
    return found;
  };

  const runWhenReady = (attempt = 0): void => {
    if (stopped) return;
    const appStore = getAppStore();
    const desktop = (window as Window & { MILLENNIUM_API?: unknown })
      .MILLENNIUM_API;
    const ready =
      !!appStore?.m_mapApps?.size &&
      (!desktop || !!desktopMainWindow() || attempt >= 60);
    // Desktop Steam stays on the login window for 15–60s+ before AppStore
    // initializes, so never give up at 15s — keep waiting up to ~9 minutes.
    if (!ready) {
      if (attempt < 200) {
        const delayMs = attempt < 30 ? 1000 : 3000;
        readyTimer = setTimeout(() => runWhenReady(attempt + 1), delayMs);
      }
      return;
    }
    unpatchMap();
    unpatchMap = patchAppMapSet((ov) => {
      if (!ov.icon_data) scheduleIconSync(800);
    });
    // Non-Steam shortcuts can land in m_mapApps slightly after built-in Steam
    // apps; re-check until shortcuts appear (or 30s passes).
    if (!hasShortcutOverviews() && attempt < 30) {
      readyTimer = setTimeout(() => runWhenReady(attempt + 1), 1000);
      return;
    }
    void loadFacets().then(run);
  };

  runWhenReady();

  const onSync = (): void => {
    void loadFacets(true).then(run);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      void loadFacets(true).then(run);
    }, 8000);
  };
  const onState = (): void => {
    // A single game install/uninstall never changes other shortcuts' playtime;
    // avoid firing ~1,300 SteamClient.Apps.GetPlaytime IPCs per state change.
    enrichAllShortcuts();
    void enrichSizes();
  };
  const onNewInLibraryToggle = (): void => {
    enrichAllShortcuts();
  };
  const onCacheUpdated = (): void => {
    syncShortcutDisplayNames();
  };
  window.addEventListener("unifideck-sync-completed", onSync);
  window.addEventListener("unifideck-game-state-changed", onState);
  window.addEventListener(NEW_IN_LIBRARY_ENABLED_EVENT, onNewInLibraryToggle);
  window.addEventListener(UNIFIDECK_CACHE_UPDATED_EVENT, onCacheUpdated);

  // Re-measure an app whose size was invalidated. Debounced because an
  // install completing fires more than one signal (download-complete and
  // the shortcut install-state flip), and `enrichSizes` walks every
  // shortcut — one pass covers however many were invalidated together.
  let resizeTimer: ReturnType<typeof setTimeout> | undefined;
  const unsubSize = onGameSizeInvalidated(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      void enrichSizes();
    }, 1000);
  });

  const unsubStop = EventBusClient.subscribe(Events.GAME_STOPPED, () => {
    clearTimeout(playtimeTimer);
    playtimeTimer = setTimeout(() => {
      void enrichPlaytime();
    }, 3000);
  });

  const unsubPlaytime = EventBusClient.subscribe(
    Events.PLAYTIME_UPDATED,
    () => {
      clearTimeout(playtimeTimer);
      playtimeTimer = setTimeout(() => {
        void enrichPlaytime();
      }, 1000);
    },
  );

  // The metacritic backfill finishes in the background AFTER the sync's
  // progress bar hits 100% (and after `onSync`'s short retry window), so
  // its long-tail scores would otherwise only appear on the next
  // resync/restart. Re-read facets + re-enrich when it signals done.
  const unsubBackfill = EventBusClient.subscribe(
    Events.METADATA_BACKFILL_COMPLETE,
    () => {
      void loadFacets(true).then(run);
    },
  );

  // Boot-time title translation backfill reconciles renames without a full
  // user sync. Reload the game cache when only renames landed so live
  // `SetShortcutName` applies them right away without restarting Steam.
  const unsubReconcile = EventBusClient.subscribe(
    Events.SHORTCUT_RECONCILE_COMPLETE,
    (payload) => {
      const added = Number(payload?.added ?? 0);
      const removed = Number(payload?.removed ?? 0);
      const renamed = Number(payload?.renamed ?? 0);
      if (renamed > 0 && added === 0 && removed === 0) {
        void loadUnifideckCache();
      }
    },
  );

  return () => {
    stopped = true;
    started = false;
    cancelIdle();
    clearTimeout(refreshTimer);
    clearTimeout(playtimeTimer);
    clearTimeout(readyTimer);
    clearTimeout(iconSyncTimer);
    window.removeEventListener("unifideck-sync-completed", onSync);
    window.removeEventListener("unifideck-game-state-changed", onState);
    window.removeEventListener(
      NEW_IN_LIBRARY_ENABLED_EVENT,
      onNewInLibraryToggle,
    );
    window.removeEventListener(UNIFIDECK_CACHE_UPDATED_EVENT, onCacheUpdated);
    clearTimeout(resizeTimer);
    try {
      unsubSize();
    } catch {
      /* ignore */
    }
    try {
      unsubStop?.();
    } catch {
      /* ignore */
    }
    try {
      unsubPlaytime?.();
    } catch {
      /* ignore */
    }
    try {
      unsubBackfill?.();
    } catch {
      /* ignore */
    }
    try {
      unsubReconcile?.();
    } catch {
      /* ignore */
    }
    try {
      unpatchMap();
    } catch {
      /* ignore */
    }
  };
}
