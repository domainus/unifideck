/**
 * Bridge merged Unifideck + Steam download state into Steam-Enhanced's
 * `SE.downloadFeed` and `__seDownloadsParts` (Desktop Steam / Millennium).
 *
 * Steam-Enhanced subscribes directly to `SteamClient.Downloads.RegisterForDownloadItems`
 * and `RegisterForDownloadOverview`, bypassing `downloadsStore.m_DownloadItems.set`.
 * Without this bridge, Steam-Enhanced's drag-and-drop (`drag.js`), hero pause/resume
 * (`hero.js`), and header rail Downloads card (`downloads-card.js`) never see
 * Unifideck rows or their merged `queue_index` / `overview.paused` values.
 *
 * Completely inert when Steam-Enhanced is not installed.
 */
import { desktopMainWindow } from "../kit";
import {
  LOCAL_CLIENT,
  type SteamDownloadItem,
  type SteamDownloadOverview,
} from "./steam-types";

interface SeDownloadFeed {
  items: unknown;
  overview: unknown;
}

interface SeDownloadsParts {
  live?: { liveOverview?: unknown };
  schedule?: () => void;
}

interface SeWindowLike {
  __se?: { downloadFeed?: SeDownloadFeed };
  __seDownloadsParts?: SeDownloadsParts;
}

interface RawClientBucket {
  remote_client_id?: string;
  item_data?: SteamDownloadItem[];
  [key: string]: unknown;
}

/** Merge our local `mergedItems` into whatever shape Steam's raw
 *  `RegisterForDownloadItems` payload had, leaving remote clients untouched. */
export function mergeFeedItemsPayload(
  raw: unknown,
  mergedItems: SteamDownloadItem[] | undefined,
): unknown {
  if (!mergedItems) return raw;
  if (Array.isArray(raw)) {
    const looksLikeBuckets =
      raw.length > 0 &&
      typeof raw[0] === "object" &&
      raw[0] !== null &&
      "item_data" in (raw[0] as Record<string, unknown>);
    if (looksLikeBuckets) {
      let replaced = false;
      const next = (raw as RawClientBucket[]).map((bucket) => {
        if (String(bucket?.remote_client_id ?? LOCAL_CLIENT) === LOCAL_CLIENT) {
          replaced = true;
          return { ...bucket, item_data: mergedItems };
        }
        return bucket;
      });
      return replaced
        ? next
        : [{ remote_client_id: LOCAL_CLIENT, item_data: mergedItems }, ...next];
    }
    return mergedItems;
  }
  return [{ remote_client_id: LOCAL_CLIENT, item_data: mergedItems }];
}

/** Merge our local `mergedOverview` when the raw overview is for the local
 *  client (or absent). Remote client overviews pass through untouched. */
export function mergeFeedOverviewPayload(
  raw: unknown,
  mergedOverview: SteamDownloadOverview | undefined,
): unknown {
  if (!mergedOverview) return raw;
  if (raw && typeof raw === "object") {
    const clientId = (raw as { remote_client_id?: unknown }).remote_client_id;
    if (clientId !== undefined && String(clientId) !== LOCAL_CLIENT) {
      return raw;
    }
  }
  return mergedOverview;
}

function candidateWindows(): SeWindowLike[] {
  const out: SeWindowLike[] = [];
  const seen = new Set<unknown>();
  const push = (w: unknown) => {
    if (w && typeof w === "object" && !seen.has(w)) {
      seen.add(w);
      out.push(w as SeWindowLike);
    }
  };
  try {
    const desk = desktopMainWindow() as { BrowserWindow?: unknown } | null;
    push(desk?.BrowserWindow);
  } catch {
    /* ignore */
  }
  try {
    const coreWin = (
      window as unknown as {
        PLUGIN_LIST?: { core?: { mainWindow?: unknown } };
      }
    ).PLUGIN_LIST?.core?.mainWindow;
    push(coreWin);
  } catch {
    /* ignore */
  }
  push(typeof window !== "undefined" ? window : null);
  return out;
}

export interface SteamEnhancedFeedBridge {
  sync(
    mergedItems: SteamDownloadItem[] | undefined,
    mergedOverview: SteamDownloadOverview | undefined,
  ): void;
  dispose(): void;
}

/**
 * Intercept `SE.downloadFeed.items` and `SE.downloadFeed.overview` so reads
 * always reflect our merged local download state, even after Steam-Enhanced's
 * own `SteamClient.Downloads.RegisterForDownload*` callbacks overwrite them.
 */
export function createSteamEnhancedFeedBridge(): SteamEnhancedFeedBridge {
  let latestItems: SteamDownloadItem[] | undefined;
  let latestOverview: SteamDownloadOverview | undefined;
  const patchedFeeds = new Map<
    SeDownloadFeed,
    { rawItems: unknown; rawOverview: unknown }
  >();

  const attachFeed = (feed: SeDownloadFeed) => {
    if (patchedFeeds.has(feed)) return;
    const state = { rawItems: feed.items, rawOverview: feed.overview };
    try {
      Object.defineProperty(feed, "items", {
        configurable: true,
        enumerable: true,
        get: () => mergeFeedItemsPayload(state.rawItems, latestItems),
        set: (v: unknown) => {
          state.rawItems = v;
        },
      });
      Object.defineProperty(feed, "overview", {
        configurable: true,
        enumerable: true,
        get: () => mergeFeedOverviewPayload(state.rawOverview, latestOverview),
        set: (v: unknown) => {
          state.rawOverview = v;
        },
      });
      patchedFeeds.set(feed, state);
    } catch {
      /* non-configurable feed object — leave untouched */
    }
  };

  return {
    sync(mergedItems, mergedOverview) {
      latestItems = mergedItems;
      latestOverview = mergedOverview;
      for (const win of candidateWindows()) {
        try {
          const feed = win.__se?.downloadFeed;
          if (feed) attachFeed(feed);
          const parts = win.__seDownloadsParts;
          if (parts?.live && mergedOverview) {
            parts.live.liveOverview = mergeFeedOverviewPayload(
              parts.live.liveOverview,
              mergedOverview,
            );
          }
          parts?.schedule?.();
        } catch {
          /* ignore cross-window or closing window errors */
        }
      }
    },
    dispose() {
      latestItems = undefined;
      latestOverview = undefined;
      for (const [feed, state] of patchedFeeds) {
        try {
          Object.defineProperty(feed, "items", {
            configurable: true,
            enumerable: true,
            writable: true,
            value: state.rawItems,
          });
          Object.defineProperty(feed, "overview", {
            configurable: true,
            enumerable: true,
            writable: true,
            value: state.rawOverview,
          });
        } catch {
          /* ignore */
        }
      }
      patchedFeeds.clear();
    },
  };
}
