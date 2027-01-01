/**
 * shortcut-icon-sync — push local PNG/JPG shortcut icons into Steam's live
 * in-memory shortcut table via `SteamClient.Apps.SetShortcutIcon`.
 *
 * Steam holds `shortcuts.vdf` in memory for the entire session and never
 * re-reads it from disk while running. Writing `icon` paths to `shortcuts.vdf`
 * from Python alone therefore has two fatal problems on Desktop Steam:
 *
 *   1. Sidebar icons stay blank (`overview.icon_data` remains empty) until
 *      Steam restarts; and
 *   2. On a normal restart (`StartRestart(false)` / Exit Steam), Steam flushes
 *      its stale in-memory `shortcuts.vdf` back to disk and overwrites every
 *      icon path Unifideck wrote.
 *
 * Additionally, `AppOverview.icon_data` is NOT a MobX `@observable` field on
 * Steam's `AppOverview` class, so already-mounted sidebar `<AssetImage>` (`i7`)
 * rows never re-render when `RequestIconDataForApp` populates `icon_data`
 * mid-session. After pushing icons via `SetShortcutIcon` +
 * `RequestIconDataForApp`, we call `forceUpdate()` on mounted `eAssetType === 4`
 * `<AssetImage>` fibers whose `app.icon_data` is now populated so sidebar icons
 * appear live without requiring scroll or restart.
 */
import { call } from "@decky/api";
import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { toUnsignedAppId } from "./appid";
import { desktopMainWindow } from "./kit";

const NON_STEAM_APP_TYPE = 1073741824;
const CHUNK_SIZE = 15;
const CHUNK_DELAY_MS = 20;

interface IconSyncOverview {
  appid: number;
  app_type: number;
  icon_data?: string | null;
  icon_data_format?: string | null;
}

interface IconSyncAppStore {
  m_mapApps?: Map<number, IconSyncOverview>;
}

interface IconSyncAppsApi {
  SetShortcutIcon?: (appId: number, path: string) => unknown;
  RequestIconDataForApp?: (appId: number) => unknown;
}

interface AssetImageFiber {
  return?: AssetImageFiber | null;
  memoizedProps?: {
    eAssetType?: number;
    app?: IconSyncOverview;
  } | null;
  stateNode?: {
    forceUpdate?: () => void;
  } | null;
}

export interface ShortcutIconSyncResult {
  applied: number;
  attempted: number;
  supported: boolean;
}

const appliedIconByAppId = new Map<number, string>();
let inFlight: Promise<ShortcutIconSyncResult> | null = null;
let shortcutsPendingRestart = false;

export const SHORTCUTS_PENDING_RESTART_EVENT =
  "unifideck-shortcuts-pending-restart";

/**
 * Latch that `shortcuts.vdf` on disk has shortcut additions or removals that
 * Steam's live in-memory table does not know about yet. Once set, live
 * `SetShortcutIcon` pushes are disabled for the rest of this Steam session so
 * Steam's C++ `SaveShortcuts()` cannot overwrite `shortcuts.vdf` with its
 * stale pre-sync shortcut list and wipe out newly synced games.
 */
export function markShortcutsPendingRestart(): void {
  const changed = !shortcutsPendingRestart;
  shortcutsPendingRestart = true;
  if (changed && typeof window !== "undefined") {
    try {
      window.dispatchEvent(new CustomEvent(SHORTCUTS_PENDING_RESTART_EVENT));
    } catch {
      /* ignore in headless/test environments */
    }
  }
}

export function isShortcutsPendingRestart(): boolean {
  return shortcutsPendingRestart;
}

function getAppStore(): IconSyncAppStore | null {
  return (
    (window as unknown as { appStore?: IconSyncAppStore }).appStore ?? null
  );
}

function getAppsApi(): IconSyncAppsApi | null {
  return (
    (window as unknown as { SteamClient?: { Apps?: IconSyncAppsApi } })
      .SteamClient?.Apps ?? null
  );
}

function getDesktopDocument(): Document | null {
  try {
    const win = desktopMainWindow() as {
      BrowserWindow?: { document?: Document };
    } | null;
    if (win?.BrowserWindow?.document) return win.BrowserWindow.document;
  } catch {
    /* ignore in tests or headless contexts */
  }
  const coreWin = (
    window as unknown as {
      PLUGIN_LIST?: { core?: { mainWindow?: { document?: Document } } };
    }
  ).PLUGIN_LIST?.core?.mainWindow;
  if (coreWin?.document) return coreWin.document;
  return typeof document !== "undefined" ? document : null;
}

/**
 * Trigger `forceUpdate()` on already-mounted Steam `<AssetImage eAssetType={4}>`
 * sidebar icon components whose non-Steam shortcut now has `icon_data`.
 */
export function refreshMountedSidebarIcons(targetAppIds?: Set<number>): number {
  const doc = getDesktopDocument();
  if (!doc?.querySelectorAll) return 0;
  const seen = new Set<object>();
  let refreshed = 0;
  const imgs = Array.from(doc.querySelectorAll("img"));
  for (const img of imgs) {
    const fiberKey = Object.keys(img).find((k) =>
      k.startsWith("__reactFiber$"),
    );
    if (!fiberKey) continue;
    let fiber = (img as unknown as Record<string, AssetImageFiber | undefined>)[
      fiberKey
    ];
    for (let depth = 0; fiber && depth < 10; depth += 1) {
      const props = fiber.memoizedProps;
      const app = props?.app;
      const inst = fiber.stateNode;
      if (
        props?.eAssetType === 4 &&
        app &&
        app.app_type === NON_STEAM_APP_TYPE &&
        typeof inst?.forceUpdate === "function" &&
        !seen.has(inst)
      ) {
        const uId = toUnsignedAppId(app.appid);
        if (
          (!targetAppIds || targetAppIds.has(uId)) &&
          typeof app.icon_data === "string" &&
          app.icon_data.length > 0
        ) {
          seen.add(inst);
          try {
            inst.forceUpdate();
            refreshed++;
          } catch {
            /* ignore unmounted component */
          }
        }
        break;
      }
      fiber = fiber.return ?? undefined;
    }
  }
  return refreshed;
}

/** Reset session tracking (used by unit tests). */
export function resetShortcutIconSyncState(): void {
  appliedIconByAppId.clear();
  inFlight = null;
  shortcutsPendingRestart = false;
}

interface ParsedShortcutIconsPayload {
  macIcons?: Record<string, unknown>;
  icons: Record<string, string>;
  vdfAppIds: string[];
  vdfUnreadable: boolean;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function parseShortcutIconsPayload(
  raw: unknown,
): ParsedShortcutIconsPayload | null {
  if (!isPlainRecord(raw)) return null;
  if ("icons" in raw && isPlainRecord(raw.icons)) {
    const vdfAppIds = Array.isArray(raw.vdf_appids)
      ? raw.vdf_appids.map(String)
      : [];
    return {
      macIcons: isPlainRecord(raw.mac_icons) ? raw.mac_icons : undefined,
      icons: raw.icons as Record<string, string>,
      vdfAppIds,
      vdfUnreadable: Boolean(raw.vdf_unreadable),
    };
  }
  return {
    icons: raw as Record<string, string>,
    vdfAppIds: [],
    vdfUnreadable: false,
  };
}

function countUnloadedDiskShortcuts(
  vdfAppIds: string[],
  appMap: Map<number, IconSyncOverview>,
): number {
  if (vdfAppIds.length === 0) return 0;
  const loaded = new Set<number>();
  for (const ov of appMap.values()) {
    if (ov && ov.app_type === NON_STEAM_APP_TYPE) {
      loaded.add(toUnsignedAppId(ov.appid));
    }
  }
  let missing = 0;
  for (const id of vdfAppIds) {
    const parsed = Number(id);
    if (Number.isFinite(parsed) && !loaded.has(toUnsignedAppId(parsed))) {
      missing++;
    }
  }
  return missing;
}

async function runSync(force: boolean): Promise<ShortcutIconSyncResult> {
  const appsApi = getAppsApi();
  const appMap = getAppStore()?.m_mapApps;
  if (typeof appsApi?.SetShortcutIcon !== "function" || !appMap) {
    return { applied: 0, attempted: 0, supported: false };
  }
  if (shortcutsPendingRestart) {
    console.log(
      "[Unifideck] syncShortcutIcons: skipped — shortcuts.vdf has pending changes awaiting Steam restart",
    );
    return { applied: 0, attempted: 0, supported: true };
  }

  let payload: ParsedShortcutIconsPayload | null = null;
  try {
    const raw = await call<[], unknown>(rpcRoutes.getShortcutIcons);
    const unwrapped = unwrapRpcEnvelope<unknown>(raw, {
      route: rpcRoutes.getShortcutIcons,
      throwing: false,
    });
    payload = parseShortcutIconsPayload(unwrapped);
  } catch {
    return { applied: 0, attempted: 0, supported: true };
  }
  if (!payload) {
    return { applied: 0, attempted: 0, supported: true };
  }
  if (payload.vdfUnreadable) {
    console.warn(
      "[Unifideck] syncShortcutIcons: skipped — shortcuts.vdf is unreadable",
    );
    return { applied: 0, attempted: 0, supported: true };
  }
  const missingInSteam = countUnloadedDiskShortcuts(payload.vdfAppIds, appMap);
  if (missingInSteam > 0) {
    // Do NOT permanently latch `shortcutsPendingRestart` here: on Steam boot,
    // `appStore.m_mapApps` populates native Steam apps before non-Steam
    // shortcuts finish hydrating. Skipping this single pass prevents clobbering
    // disk while letting boot retries succeed once shortcuts finish loading.
    console.log(
      `[Unifideck] syncShortcutIcons: skipped — ${missingInSteam} shortcut(s) on disk are not yet loaded in Steam (awaiting hydration/restart)`,
    );
    return { applied: 0, attempted: 0, supported: true };
  }
  const { icons } = payload;

  const pending: Array<{
    appId: number;
    unsignedId: number;
    path: string;
    ov: IconSyncOverview;
  }> = [];
  let shortcutCount = 0;
  for (const ov of appMap.values()) {
    if (!ov || ov.app_type !== NON_STEAM_APP_TYPE) continue;
    shortcutCount++;
    const unsignedId = toUnsignedAppId(ov.appid);
    const iconPath = icons[String(unsignedId)];
    if (!iconPath) continue;
    const custom = payload.macIcons?.[String(unsignedId)];
    if (typeof custom === "string" && custom && ov.icon_data === custom)
      continue;
    if (!custom && !force) {
      const hasLiveIcon =
        typeof ov.icon_data === "string" && ov.icon_data.length > 0;
      if (hasLiveIcon || appliedIconByAppId.get(unsignedId) === iconPath) {
        continue;
      }
    }
    pending.push({ appId: ov.appid, unsignedId, path: iconPath, ov });
  }

  let applied = 0;
  const targetIds = new Set<number>();
  for (let i = 0; i < pending.length; i += CHUNK_SIZE) {
    const chunk = pending.slice(i, i + CHUNK_SIZE);
    for (const item of chunk) {
      try {
        // NotProton renders the PE resource on RequestIconDataForApp. Use
        // the grid image directly without changing the Steam launch target.
        const custom = payload.macIcons?.[String(item.unsignedId)];
        if (typeof custom === "string" && custom) {
          item.ov.icon_data_format = custom.startsWith("iVBOR")
            ? "png"
            : "jpeg";
          item.ov.icon_data = custom;
          targetIds.add(item.unsignedId);
          applied++;
          console.log(
            `[Unifideck] Applied custom Mac icon for ${item.unsignedId}`,
          );
          continue;
        }
        // If replacing an icon at the exact same path, clear first so Steam's
        // C++ SetShortcutIcon does not short-circuit on string equality.
        if (force && appliedIconByAppId.get(item.unsignedId) === item.path) {
          await Promise.resolve(appsApi.SetShortcutIcon(item.appId, ""));
        }
        await Promise.resolve(appsApi.SetShortcutIcon(item.appId, item.path));
        item.ov.icon_data = undefined;
        item.ov.icon_data_format = undefined;
        appliedIconByAppId.set(item.unsignedId, item.path);
        targetIds.add(item.unsignedId);
        appsApi.RequestIconDataForApp?.(item.appId);
        applied++;
      } catch {
        /* keep going for remaining shortcuts */
      }
    }
    if (i + CHUNK_SIZE < pending.length) {
      await new Promise((r) => setTimeout(r, CHUNK_DELAY_MS));
    }
  }

  if (applied > 0) {
    // Steam's SetShortcutIcon / RequestIconDataForApp IPCs settle asynchronously
    // on C++ worker threads; re-request any still-empty shortcuts and force
    // already-mounted sidebar <AssetImage> rows to pick up the new icon_data.
    setTimeout(() => {
      if (typeof appsApi.RequestIconDataForApp === "function") {
        for (const item of pending) {
          if (!item.ov.icon_data) {
            try {
              appsApi.RequestIconDataForApp(item.appId);
            } catch {
              /* ignore */
            }
          }
        }
      }
      refreshMountedSidebarIcons(targetIds);
    }, 600);
    setTimeout(() => {
      refreshMountedSidebarIcons(targetIds);
    }, 1800);
  }

  if (applied > 0 || shortcutCount > 0) {
    console.log(
      `[Unifideck] syncShortcutIcons: applied ${applied}/${
        pending.length
      } (shortcuts=${shortcutCount}, iconsOnDisk=${
        Object.keys(icons).length
      }, force=${force})`,
    );
  }
  return { applied, attempted: pending.length, supported: true };
}

/**
 * Push local shortcut PNG/JPG icons into Steam's live in-memory store.
 *
 * - `force: false` (boot/sync): heals shortcuts whose `overview.icon_data` is
 *   currently empty.
 * - `force: true` (post-artwork fetch / replace images): refreshes every
 *   shortcut with an on-disk icon so replaced icons update immediately.
 */
export async function syncShortcutIcons(
  opts: { force?: boolean } = {},
): Promise<ShortcutIconSyncResult> {
  const force = Boolean(opts.force);
  if (inFlight) {
    const prev = await inFlight;
    if (!force) return prev;
  }
  const task = runSync(force).finally(() => {
    if (inFlight === task) inFlight = null;
  });
  inFlight = task;
  return task;
}
