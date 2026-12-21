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
 * Calling `SteamClient.Apps.SetShortcutIcon(appId, iconPath)` updates Steam's
 * in-memory shortcut entry immediately — sidebar icons appear live and survive
 * subsequent Steam shutdowns/restarts.
 */
import { call } from "@decky/api";
import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { toUnsignedAppId } from "./appid";

const NON_STEAM_APP_TYPE = 1073741824;
const CHUNK_SIZE = 25;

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

export interface ShortcutIconSyncResult {
  applied: number;
  attempted: number;
  supported: boolean;
}

const appliedIconByAppId = new Map<number, string>();
let inFlight: Promise<ShortcutIconSyncResult> | null = null;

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

/** Reset session tracking (used by unit tests). */
export function resetShortcutIconSyncState(): void {
  appliedIconByAppId.clear();
  inFlight = null;
}

async function runSync(force: boolean): Promise<ShortcutIconSyncResult> {
  const appsApi = getAppsApi();
  const appMap = getAppStore()?.m_mapApps;
  if (typeof appsApi?.SetShortcutIcon !== "function" || !appMap) {
    return { applied: 0, attempted: 0, supported: false };
  }

  let icons: Record<string, string> | null = null;
  try {
    const raw = await call<[], unknown>(rpcRoutes.getShortcutIcons);
    const unwrapped = unwrapRpcEnvelope<unknown>(raw, {
      route: rpcRoutes.getShortcutIcons,
      throwing: false,
    });
    if (
      unwrapped &&
      typeof unwrapped === "object" &&
      !Array.isArray(unwrapped)
    ) {
      icons = unwrapped as Record<string, string>;
    }
  } catch {
    return { applied: 0, attempted: 0, supported: true };
  }
  if (!icons) {
    return { applied: 0, attempted: 0, supported: true };
  }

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
    if (!force) {
      const hasLiveIcon =
        typeof ov.icon_data === "string" && ov.icon_data.length > 0;
      if (hasLiveIcon || appliedIconByAppId.get(unsignedId) === iconPath) {
        continue;
      }
    }
    pending.push({ appId: ov.appid, unsignedId, path: iconPath, ov });
  }

  let applied = 0;
  for (let i = 0; i < pending.length; i += CHUNK_SIZE) {
    const chunk = pending.slice(i, i + CHUNK_SIZE);
    for (const item of chunk) {
      try {
        await Promise.resolve(appsApi.SetShortcutIcon(item.appId, item.path));
        // Clear any stale cached empty icon_data so Steam's GetIconURLForApp /
        // RequestIconDataForApp reloads the new PNG instead of staying stuck on "".
        item.ov.icon_data = undefined;
        item.ov.icon_data_format = undefined;
        appliedIconByAppId.set(item.unsignedId, item.path);
        appsApi.RequestIconDataForApp?.(item.appId);
        applied++;
      } catch {
        /* keep going for remaining shortcuts */
      }
    }
    if (i + CHUNK_SIZE < pending.length) {
      await new Promise((r) => setTimeout(r, 0));
    }
  }

  if (applied > 0 && typeof appsApi.RequestIconDataForApp === "function") {
    // Steam's SetShortcutIcon IPC persists asynchronously on C++ worker thread;
    // follow up briefly for any shortcut whose icon_data is still empty.
    setTimeout(() => {
      for (const item of pending) {
        if (!item.ov.icon_data) {
          try {
            appsApi.RequestIconDataForApp?.(item.appId);
          } catch {
            /* ignore */
          }
        }
      }
    }, 400);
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
