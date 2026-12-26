/**
 * Desktop Steam's non-Steam shortcut explanation section (`hpr` in
 * `chunk~5ad53110ba.js`), which sits directly below the Play Bar on every
 * non-Steam shortcut page and displays `#AppDetails_Shortcut_Explanation`
 * ("Some detailed information on ... is unavailable because it is a
 * non-Steam game or mod.").
 *
 * Unlike GamepadUI, Desktop Steam does not mount a `TabbedPage` for
 * Game Info, so `patchTabbedPage` is a no-op there. Patching this plain
 * `React.Component` class's `prototype.render` lets us replace that notice
 * with Unifideck's Desktop Game Info section for Unifideck shortcuts while
 * leaving the user's own non-Steam shortcuts untouched.
 */
import type { ReactNode } from "react";
import { isUnifideckAppId } from "./gate";
import { patchSlot } from "./slot-patch";
import {
  findExportInModule,
  getBackend,
  isClassComponent,
  viteModules,
} from "../steam-modules";

interface NoticeClass {
  prototype: Record<string, unknown>;
}

const NON_STEAM_NOTICE_NEEDLES = [
  "#AppDetails_Shortcut_Explanation",
  "availableOffline",
] as const;

export type DesktopNonSteamRenderer = (
  appId: number,
  overview: object,
  fallback: () => ReactNode,
) => ReactNode;

interface NoticeInstance {
  props?: {
    overview?: {
      appid?: unknown;
      [key: string]: unknown;
    };
  };
}

/** Find Steam's Desktop non-Steam explanation component class. */
export function findNonSteamNotice(): NoticeClass | null {
  if (getBackend() !== "vite") {
    return findExportInModule(
      NON_STEAM_NOTICE_NEEDLES,
      isClassComponent,
    ) as NoticeClass | null;
  }
  const hit = viteModules.only(
    viteModules.findBySource(NON_STEAM_NOTICE_NEEDLES, isClassComponent),
  );
  return hit && isClassComponent(hit.value)
    ? (hit.value as unknown as NoticeClass)
    : null;
}

/**
 * Patch Desktop Steam's non-Steam explanation component so Unifideck
 * shortcuts render `renderInfo` instead of Steam's "unavailable" notice.
 * Returns a disposer, or `null` when the component is absent (e.g. on
 * GamepadUI-only bundles).
 */
export function patchDesktopNonSteamNotice(
  renderInfo: DesktopNonSteamRenderer,
): (() => void) | null {
  const cls = findNonSteamNotice();
  if (!cls) return null;
  return patchSlot<() => ReactNode>(
    cls.prototype,
    "render",
    (original) =>
      function unifideckNonSteamNotice(this: unknown) {
        try {
          const overview = (this as NoticeInstance | null)?.props?.overview;
          if (overview && isUnifideckAppId(overview.appid)) {
            return renderInfo(overview.appid, overview, () =>
              original.call(this),
            );
          }
        } catch (e) {
          console.error(
            "[Unifideck NativeDetails] desktop game info left stock:",
            e,
          );
        }
        return original.call(this);
      },
  );
}
