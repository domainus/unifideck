/**
 * Steam-Enhanced theme compatibility layer for Desktop Steam (Millennium v3).
 *
 * Steam-Enhanced (`Steam-Enhanced` Millennium theme) restyles library tiles,
 * the game-page play bar, Home Spotlight, and the Millennium Desktop Sidebar,
 * and adds interactive quick-action overlays driven by Steam's native
 * `AppOverview.installed` flag. Because Steam marks every non-Steam shortcut
 * as `installed: true`, three visual/behavioral conflicts happen for Unifideck
 * shortcuts unless reconciled:
 *
 *  1. Library cover quick-action chip (`.se-cover-chip`): Steam-Enhanced
 *     renders a green Play chip (`data-state="ready"`) on UNINSTALLED
 *     Unifideck games and calls `runGame` / `installGame` on click — bypassing
 *     our patched `AppActionButton`. Here we flip the chip to Steam-Enhanced's
 *     blue Install state (`data-state="install"`) for uninstalled Unifideck
 *     shortcuts and intercept capture-phase clicks on uninstalled games to
 *     navigate cleanly to their App Details page (`navigateToApp`).
 *  2. Game-page Play button icon (`data-se-pb-tone="install"`): Steam-Enhanced
 *     defaults `data-se-pb-icon` to `"refresh"` (Update) when Steam's native
 *     `[data-se-stat="space"]` node is absent (true for shortcuts). We correct
 *     `data-se-pb-icon` to `"install"` for uninstalled Unifideck shortcuts so
 *     Steam-Enhanced renders its Download/Install glyph.
 *  3. Library tile store badges (`[data-unifideck-badge]`): styled with
 *     Steam-Enhanced's `--se-*` frosted-pill tokens at bottom-right so they
 *     pair cleanly opposite `.se-cover-chip` (bottom-left) and stay crisp
 *     above Steam-Enhanced's cover overlays.
 *
 * Completely inert on SteamOS / Decky or when Steam-Enhanced is not active.
 */
import {
  getUnifideckGame,
  UNIFIDECK_CACHE_UPDATED_EVENT,
} from "../library-filters";
import { desktopMainWindow } from "./kit";
import { navigateToApp } from "./navigate-to-app";

const STYLE_ID = "unifideck-steam-enhanced-compat";
const CHIP_SELECTOR = ".se-cover-chip";
const SPOTLIGHT_PLAY_SELECTOR = ".se-hs-play";
const DOWNLOADS_PLAY_SELECTOR = '[data-se-dl-action="play"]';
const PLAY_BTN_SELECTOR = '[data-se-pb-tone="install"]';

export const STEAM_ENHANCED_COMPAT_CSS = `
/* Store badge pill on library tiles — sits bottom-right opposite .se-cover-chip */
[data-unifideck-badge] {
  z-index: 15 !important;
  border-radius: var(--se-radius-sm, 4px) !important;
  background: var(--se-chip-hover, rgba(0, 0, 0, 0.72)) !important;
  box-shadow: inset 0 0 0 1px var(--se-white-12, rgba(255, 255, 255, 0.14)) !important;
  padding: 2px 5px !important;
}
/* Keep Steam-Enhanced glass play button clean with Unifideck's split arrow */
.unifideck-play-from {
  border-radius: var(--se-radius-lg, 8px) !important;
}
/* Steam-Enhanced Desktop play-bar stat icons, cloud status block & spacing.
 * Uses data-unifideck-stat (never overwritten by Steam-Enhanced's placeStatKinds). */
[data-unifideck-stats] [data-unifideck-stat="size"]:not(#se-none) {
  --se-stat-icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'%3E%3Cg fill='white' fill-opacity='.32' stroke='none'%3E%3Crect x='3.5' y='13' width='17' height='6' rx='2'/%3E%3C/g%3E%3Crect x='3.5' y='13' width='17' height='6' rx='2'/%3E%3Cpath d='M5 13l2.5-7h9L19 13'/%3E%3Cpath d='M16.5 16h.01'/%3E%3C/svg%3E") !important;
}
[data-unifideck-stats] [data-unifideck-stat="space"]:not(#se-none) {
  --se-stat-icon: var(--se-icon-drive-download) !important;
}
[data-unifideck-stats] [data-unifideck-stat="last"]:not(#se-none) {
  --se-stat-icon: var(--se-icon-calendar) !important;
}
[data-unifideck-stats] [data-unifideck-stat="play"]:not(#se-none) {
  --se-stat-icon: var(--se-icon-hourglass, var(--se-icon-clock)) !important;
}
[data-unifideck-stats] [data-unifideck-stat="cloud"]:not(#se-none),
[data-unifideck-cloud-stat]:not(#se-none) {
  --se-stat-icon: var(--se-icon-cloud, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.85' stroke-linecap='round' stroke-linejoin='round'%3E%3Cg fill='%23000' fill-opacity='.32' stroke='none'%3E%3Cpath d='M7 18.5a4.2 4.2 0 0 1-.6-8.4A5.6 5.6 0 0 1 17.2 9a4.7 4.7 0 0 1 .3 9.5z'/%3E%3C/g%3E%3Cpath d='M7 18.5a4.2 4.2 0 0 1-.6-8.4A5.6 5.6 0 0 1 17.2 9a4.7 4.7 0 0 1 .3 9.5z'/%3E%3C/svg%3E")) !important;
}
/* Strip stock Steam section chrome around our Desktop Game Info card under Steam-Enhanced */
:is(div, section):has(> [data-unifideck-desktop-info]):not(#se-none),
:is(div, section):has(> * > [data-unifideck-desktop-info]):not(#se-none) {
  background: transparent !important;
  box-shadow: none !important;
  border: 0 !important;
}
[data-unifideck-desktop-info]:not(#se-none) {
  background: var(--se-glass-bar, var(--se-surface, rgba(255, 255, 255, 0.04))) !important;
  box-shadow: inset 0 0 0 1px var(--se-hairline, rgba(255, 255, 255, 0.08)), var(--se-shadow-md, none) !important;
  border-radius: var(--se-radius-lg, 14px) !important;
}
[data-unifideck-stats]:not(#se-none) {
  margin-inline-start: var(--se-space-5, 24px) !important;
}
[data-unifideck-cloud-stat] .unifideck-cloud-stat-icon {
  display: none !important;
}
[data-unifideck-cloud-stat]:not(#se-none) {
  margin-inline-start: calc(var(--se-space-5, 24px) - var(--se-space-2, 8px)) !important;
  padding-inline: var(--se-space-2, 8px) !important;
  border-radius: var(--se-radius-sm, 6px) !important;
  transition: background 140ms ease !important;
}
[data-unifideck-cloud-stat][role="button"]:hover:not(#se-none) {
  background: var(--se-hover, rgba(255, 255, 255, 0.06)) !important;
}
[data-unifideck-cloud-stat][role="button"]:hover:not(#se-none)::before {
  background: var(--se-accent) !important;
}
[data-unifideck-cloud-stat][data-unifideck-cloud-problem="1"]:not(#se-none)::before {
  background: var(--se-warning, #f5a623) !important;
}
[data-unifideck-uninstall="desktop"]:not(#se-none) {
  margin-inline-start: calc(var(--se-space-5, 24px) - var(--se-space-2, 8px)) !important;
  margin-inline-end: 0 !important;
}
/* Native Steam-Enhanced duotone icons for Unifideck game context menu items */
[data-se-lib-menu] .unifideck-se-menu-item {
  display: contents;
}
[data-se-lib-menu] [data-se-gm].unifideck-se-menu-item::before,
[data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-item)::before {
  background: currentColor !important;
}
[data-se-lib-menu] .unifideck-se-menu-exe,
[data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-exe) {
  --se-gm-icon: var(--se-icon-console, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E%3Crect x='3' y='4.5' width='18' height='15' rx='2.5'/%3E%3Cpath d='M7.5 10l3 2.5-3 2.5M12.5 15h4'/%3E%3C/svg%3E"));
}
[data-se-lib-menu] .unifideck-se-menu-cloud,
[data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-cloud) {
  --se-gm-icon: var(--se-icon-cloud, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E%3Cg fill='%23000' fill-opacity='.32' stroke='none'%3E%3Cpath d='M7 18.5a4.2 4.2 0 0 1-.6-8.4A5.6 5.6 0 0 1 17.2 9a4.7 4.7 0 0 1 .3 9.5z'/%3E%3C/g%3E%3Cpath d='M7 18.5a4.2 4.2 0 0 1-.6-8.4A5.6 5.6 0 0 1 17.2 9a4.7 4.7 0 0 1 .3 9.5z'/%3E%3C/svg%3E"));
}
[data-se-lib-menu] .unifideck-se-menu-p2p,
[data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-p2p) {
  --se-gm-icon: var(--se-icon-lan, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E%3Cg fill='%23000' fill-opacity='.32' stroke='none'%3E%3Crect x='9' y='3' width='6' height='5' rx='1'/%3E%3C/g%3E%3Crect x='9' y='3' width='6' height='5' rx='1'/%3E%3Crect x='3' y='16' width='6' height='5' rx='1'/%3E%3Crect x='15' y='16' width='6' height='5' rx='1'/%3E%3Cpath d='M12 8v4M6 16v-4h12v4'/%3E%3C/svg%3E"));
}
[data-se-lib-menu] .unifideck-se-menu-uninstall,
[data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-uninstall) {
  --se-gm-icon: var(--se-icon-trash, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M4 7h16M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5'/%3E%3C/svg%3E"));
}
/* Restore photo glyph for Easy SteamGrid (SE 1.9.7 marks third-party submenus as data-se-gm='sub' with background:none) */
[data-se-lib-menu] [data-se-gm='easygrid']::before,
[data-se-lib-menu] [data-se-gm][data-unifideck-easygrid]::before {
  background: currentColor !important;
}
[data-se-lib-menu] [data-se-gm='easygrid'],
[data-se-lib-menu] [data-se-gm][data-unifideck-easygrid] {
  --se-gm-icon: var(--se-icon-photo, url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E%3Cg fill='%23000' fill-opacity='.32' stroke='none'%3E%3Crect x='3.5' y='4.5' width='17' height='15' rx='2.5'/%3E%3C/g%3E%3Crect x='3.5' y='4.5' width='17' height='15' rx='2.5'/%3E%3Cpath d='M3.5 16l4.5-4.5 4 4 2.5-2.5 6 6'/%3E%3Ccircle cx='15.5' cy='9.5' r='1.5'/%3E%3C/svg%3E"));
}
/* macOS Steam-Enhanced compatibility: keep traffic lights clear of sidebar toggle & brand */
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .d6lC1DgobB8- .title-area.OSX .title-area-highlight {
  display: none !important;
}
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .d6lC1DgobB8- ._4YWFTMJvaL0- .title-area.OSX .title-bar-actions.window-controls {
  height: var(--se-rail-bar, 48px) !important;
  max-height: none !important;
  align-items: center !important;
  margin-inline-start: 12px !important;
  gap: 2px;
}
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .se-list-toggle:not(#se-none) {
  top: var(--se-rail-top, 53px) !important;
}
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .d6lC1DgobB8- .AvYYV-KXj-0-:not(#se-none) {
  top: calc(var(--se-rail-top, 53px) + var(--se-rail-btn, 40px) + var(--se-rail-gap, 9px)) !important;
  max-height: calc(100vh - var(--se-rail-top, 53px) - var(--se-rail-btn, 40px) - var(--se-rail-gap, 9px)) !important;
}
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .se-list-brand:not(#se-none),
html body.se-header-actions-ready:has(.d6lC1DgobB8- .title-area.OSX) .d6lC1DgobB8- .wea-05Lcymo-:not(#se-none) {
  inset-inline-start: 80px !important;
}
:root [data-se-lib-menu] .unifideck-se-menu-uninstall:not(#se-none),
:root [data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-uninstall):not(#se-none) {
  color: var(--se-danger) !important;
}
:root [data-se-lib-menu] .unifideck-se-menu-uninstall:is(:hover, :focus-visible, ._1Zkw8Hwe0PE-, .gpfocus):not(#se-none),
:root [data-se-lib-menu] [data-se-gm]:has(.unifideck-se-menu-uninstall):is(:hover, :focus-visible, ._1Zkw8Hwe0PE-, .gpfocus):not(#se-none) {
  background: var(--se-danger-surface) !important;
  color: var(--se-danger-text) !important;
}
`;

interface FiberLike {
  return?: FiberLike | null;
  memoizedProps?: Record<string, unknown> | null;
}

function readAppIdFromFiber(el: Element | null): number | null {
  if (!el) return null;
  const fiberKey = Object.keys(el).find((k) => k.startsWith("__reactFiber$"));
  if (!fiberKey) return null;
  let fiber = (el as unknown as Record<string, FiberLike | undefined>)[
    fiberKey
  ];
  for (let depth = 0; fiber && depth < 14; depth += 1) {
    const props = fiber.memoizedProps;
    const candidate =
      (props?.app as { appid?: unknown } | undefined)?.appid ??
      (props?.overview as { appid?: unknown } | undefined)?.appid ??
      props?.appid;
    if (typeof candidate === "number" && candidate > 0) {
      return candidate;
    }
    fiber = fiber.return ?? undefined;
  }
  return null;
}

/** Resolve the Steam appId owning a Steam-Enhanced cover chip element. */
export function resolveChipAppId(chip: Element): number | null {
  const parent = chip.parentElement;
  const fromParent = readAppIdFromFiber(parent);
  if (fromParent != null) return fromParent;
  const fromChip = readAppIdFromFiber(chip);
  if (fromChip != null) return fromChip;
  const img = parent?.querySelector<HTMLImageElement>("img[src]");
  const src = img?.getAttribute("src") ?? "";
  const match = /\/(?:customimages|assets|apps)\/(\d+)/.exec(src);
  if (match) {
    const id = Number(match[1]);
    if (Number.isFinite(id) && id > 0) return id;
  }
  return null;
}

/**
 * Reconcile a single Steam-Enhanced `.se-cover-chip` with Unifideck's real
 * install state. Returns the target appId when the chip belongs to an
 * uninstalled Unifideck shortcut, else `null`.
 */
export function reconcileCoverChip(chip: Element): number | null {
  const appId = resolveChipAppId(chip);
  if (appId == null) return null;
  const game = getUnifideckGame(appId);
  if (!game) return null;

  if (!game.isInstalled) {
    if (chip.getAttribute("data-state") === "ready") {
      chip.setAttribute("data-state", "install");
      chip.setAttribute("data-se-tip", "Install");
    }
    chip.setAttribute("data-unifideck-uninstalled", "1");
    return appId;
  }

  chip.removeAttribute("data-unifideck-uninstalled");
  return null;
}

/**
 * Tag Easy SteamGrid submenu rows inside Steam-Enhanced game context menus so
 * our CSS restores its photo icon and subtitle (SE 1.9.7 classifies third-party
 * submenus as `data-se-gm="sub"`, which hides `::before` via `background: none`).
 */
export function syncEasyGridMenuItems(doc: Document): void {
  const rows = doc.querySelectorAll(
    "[data-se-lib-menu] [data-se-gm='sub'], [data-se-lib-menu] [data-se-gm='other']",
  );
  rows.forEach((row) => {
    if (row.textContent?.trim() !== "Easy SteamGrid") return;
    if (!row.hasAttribute("data-unifideck-easygrid")) {
      row.setAttribute("data-unifideck-easygrid", "");
    }
    if (!row.hasAttribute("data-se-gm-hint")) {
      row.setAttribute("data-se-gm-hint", "Browse and replace artwork");
    }
  });
}

/**
 * Sync Steam-Enhanced's game-page Install icon (`data-se-pb-icon`): Steam-
 * Enhanced falls back to `"refresh"` (Update) when `[data-se-stat="space"]`
 * is missing on a shortcut; restore `"install"` for uninstalled Unifideck games.
 */
export function syncPlayButtonInstallIcon(btnContainer: Element): void {
  const appId = readAppIdFromFiber(btnContainer);
  if (appId == null) return;
  const game = getUnifideckGame(appId);
  if (!game || game.isInstalled) return;
  if (btnContainer.getAttribute("data-se-pb-icon") === "refresh") {
    btnContainer.setAttribute("data-se-pb-icon", "install");
  }
}

/** Find the inner clickable element inside a Steam-Enhanced Completed-row
 *  Play action (`[data-se-dl-action="play"]`). Steam's `<AppActionButton>`
 *  places `onClick` on its inner child rather than the outer `.PlayButton`
 *  wrapper, and Steam-Enhanced's `display: contents` rule collapses that
 *  child's box so clicks on the icon or button padding miss it. */
function findInnerClickable(container: Element): HTMLElement | null {
  const candidates = Array.from(container.querySelectorAll<HTMLElement>("*"));
  for (const el of candidates) {
    if (el.tagName === "SVG" || el.closest("svg")) continue;
    const propsKey = Object.keys(el).find((k) => k.startsWith("__reactProps$"));
    if (propsKey) {
      const props = (el as unknown as Record<string, Record<string, unknown>>)[
        propsKey
      ];
      if (
        typeof props?.onClick === "function" ||
        typeof props?.onMouseUp === "function"
      ) {
        return el;
      }
    }
  }
  return container.querySelector<HTMLElement>(
    'button, [role="button"], .KdVXoRuMVqo-',
  );
}

/**
 * Capture-phase click handler for Steam-Enhanced quick-action controls.
 *
 * 1. Prevents Steam-Enhanced's native `runGame` / `installGame` from firing on
 *    an uninstalled Unifideck shortcut (which would fail or open Steam's native
 *    install wizard) and navigates to the game's page instead.
 * 2. Forwards clicks on Steam-Enhanced's Downloads-page Completed Play button
 *    (`[data-se-dl-action="play"]`) when the click lands on the outer wrapper
 *    or prepended `.se-dl-icon` instead of Steam's inner clickable button.
 */
export function handleSteamEnhancedClick(event: Event): boolean {
  const target = event.target as Element | null;
  if (!target?.closest) return false;

  const dlPlay = target.closest(DOWNLOADS_PLAY_SELECTOR);
  if (dlPlay) {
    const inner = findInnerClickable(dlPlay);
    if (inner && inner !== target && !inner.contains(target)) {
      event.stopImmediatePropagation?.();
      event.stopPropagation();
      event.preventDefault();
      inner.click();
      return true;
    }
    return false;
  }

  const chip = target.closest(CHIP_SELECTOR);
  if (chip) {
    const appId = resolveChipAppId(chip);
    const game = appId != null ? getUnifideckGame(appId) : null;
    if (appId != null && game && !game.isInstalled) {
      event.stopImmediatePropagation?.();
      event.stopPropagation();
      event.preventDefault();
      navigateToApp(appId);
      return true;
    }
    return false;
  }

  const spotlightBtn = target.closest(SPOTLIGHT_PLAY_SELECTOR);
  if (spotlightBtn) {
    const stage = spotlightBtn.closest("[data-appid], .se-hs-stage");
    const attrId = Number(stage?.getAttribute("data-appid"));
    const appId =
      Number.isFinite(attrId) && attrId > 0
        ? attrId
        : readAppIdFromFiber(stage ?? spotlightBtn);
    const game = appId != null ? getUnifideckGame(appId) : null;
    if (appId != null && game && !game.isInstalled) {
      event.stopImmediatePropagation?.();
      event.stopPropagation();
      event.preventDefault();
      navigateToApp(appId);
      return true;
    }
  }
  return false;
}

function getDesktopDocument(): Document | null {
  const win = desktopMainWindow() as {
    BrowserWindow?: { document?: Document };
  } | null;
  if (win?.BrowserWindow?.document) return win.BrowserWindow.document;
  const coreWin = (
    window as unknown as {
      PLUGIN_LIST?: { core?: { mainWindow?: { document?: Document } } };
    }
  ).PLUGIN_LIST?.core?.mainWindow;
  if (coreWin?.document) return coreWin.document;
  return typeof document !== "undefined" ? document : null;
}

function isSteamEnhancedPresent(doc: Document): boolean {
  const w = window as unknown as {
    __seCoverState?: unknown;
    MILLENNIUM_API?: unknown;
  };
  if (w.__seCoverState) return true;
  if (
    doc.querySelector(
      ".se-cover-chip, .se-hs-play, [data-se-lmx], [data-se-pb-tone], .se-dl-backdrop",
    )
  ) {
    return true;
  }
  const rootStyle = doc.documentElement
    ? getComputedStyle(doc.documentElement).getPropertyValue("--se-accent")
    : "";
  return Boolean(rootStyle.trim());
}

interface PopupLike {
  window?: { document?: Document };
  m_popup?: { document?: Document };
}

interface PopupManagerLike {
  GetPopups?: () => Iterable<PopupLike>;
  m_mapPopups?: { values?: () => Iterable<PopupLike> };
  AddPopupCreatedCallback?: (cb: (popup: PopupLike) => void) => {
    Unregister?: () => void;
  };
}

function injectStyleIntoDocument(doc: Document | null | undefined): void {
  if (!doc?.head) return;
  const existing = doc.getElementById(STYLE_ID);
  if (existing) {
    if (existing.textContent !== STEAM_ENHANCED_COMPAT_CSS) {
      existing.textContent = STEAM_ENHANCED_COMPAT_CSS;
    }
    return;
  }
  const style = doc.createElement("style");
  style.id = STYLE_ID;
  style.textContent = STEAM_ENHANCED_COMPAT_CSS;
  doc.head.appendChild(style);
}

/**
 * Start the Steam-Enhanced compatibility layer on Desktop Steam (Millennium).
 * Safe no-op outside Millennium or when Steam-Enhanced is not active.
 */
export function startSteamEnhancedCompat(): () => void {
  const isMillennium = Boolean(
    (window as unknown as { MILLENNIUM_API?: unknown }).MILLENNIUM_API,
  );
  if (!isMillennium) return () => {};

  let attachedDoc: Document | null = null;
  let observer: MutationObserver | null = null;
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;
  let attachTimer: ReturnType<typeof setInterval> | null = null;
  let popupUnsub: (() => void) | null = null;
  const styledPopupDocs = new Set<Document>();
  const popupObservers = new Map<Document, MutationObserver>();

  function releasePopup(event: Event) {
    const doc = (event.currentTarget as Window).document;
    popupObservers.get(doc)?.disconnect();
    popupObservers.delete(doc);
    styledPopupDocs.delete(doc);
    doc.getElementById(STYLE_ID)?.remove();
  }

  const syncPopupStyle = (popup: PopupLike | null | undefined) => {
    const popupDoc = popup?.window?.document ?? popup?.m_popup?.document;
    if (!popupDoc || popupDoc === attachedDoc) return;
    if (!attachedDoc || !isSteamEnhancedPresent(attachedDoc)) return;
    injectStyleIntoDocument(popupDoc);
    if (!styledPopupDocs.has(popupDoc)) {
      styledPopupDocs.add(popupDoc);
      popupDoc.defaultView?.addEventListener("pagehide", releasePopup, {
        once: true,
      });
    }
    syncEasyGridMenuItems(popupDoc);
    if (
      !popupObservers.has(popupDoc) &&
      typeof MutationObserver !== "undefined" &&
      popupDoc.body
    ) {
      const popObs = new MutationObserver(() => {
        try {
          syncEasyGridMenuItems(popupDoc);
        } catch {
          /* ignore closing popup */
        }
      });
      popObs.observe(popupDoc.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["data-se-gm"],
      });
      popupObservers.set(popupDoc, popObs);
    }
  };

  const syncAllPopups = () => {
    const pm = (window as unknown as { g_PopupManager?: PopupManagerLike })
      .g_PopupManager;
    if (!pm) return;
    if (!popupUnsub && typeof pm.AddPopupCreatedCallback === "function") {
      const reg = pm.AddPopupCreatedCallback((popup) => {
        try {
          syncPopupStyle(popup);
        } catch {
          /* ignore closing popup */
        }
      });
      popupUnsub = reg?.Unregister ?? null;
    }
    const popups =
      typeof pm.GetPopups === "function"
        ? pm.GetPopups()
        : typeof pm.m_mapPopups?.values === "function"
        ? pm.m_mapPopups.values()
        : null;
    if (popups) {
      for (const popup of popups) {
        try {
          syncPopupStyle(popup);
        } catch {
          /* ignore closing popup */
        }
      }
    }
  };

  const reconcileAll = (doc: Document) => {
    if (!isSteamEnhancedPresent(doc)) return;
    injectStyleIntoDocument(doc);
    syncAllPopups();
    doc.querySelectorAll(CHIP_SELECTOR).forEach((chip) => {
      try {
        reconcileCoverChip(chip);
      } catch {
        /* ignore detached nodes */
      }
    });
    doc.querySelectorAll(PLAY_BTN_SELECTOR).forEach((btn) => {
      try {
        syncPlayButtonInstallIcon(btn);
      } catch {
        /* ignore detached nodes */
      }
    });
    try {
      syncEasyGridMenuItems(doc);
    } catch {
      /* ignore detached nodes */
    }
  };

  const scheduleReconcile = () => {
    if (debounceTimer || !attachedDoc) return;
    const doc = attachedDoc;
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      reconcileAll(doc);
    }, 220);
  };

  const detach = () => {
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    observer?.disconnect();
    observer = null;
    popupUnsub?.();
    popupUnsub = null;
    for (const popObs of popupObservers.values()) {
      try {
        popObs.disconnect();
      } catch {
        /* ignore closed popup */
      }
    }
    popupObservers.clear();
    for (const pdoc of styledPopupDocs) {
      try {
        pdoc.defaultView?.removeEventListener("pagehide", releasePopup);
        pdoc.getElementById(STYLE_ID)?.remove();
      } catch {
        /* ignore closed popup */
      }
    }
    styledPopupDocs.clear();
    if (attachedDoc) {
      attachedDoc.removeEventListener("click", handleSteamEnhancedClick, true);
      attachedDoc.getElementById(STYLE_ID)?.remove();
      attachedDoc = null;
    }
  };

  const attach = () => {
    const doc = getDesktopDocument();
    if (!doc || doc === attachedDoc) return;
    detach();
    attachedDoc = doc;
    doc.addEventListener("click", handleSteamEnhancedClick, true);
    if (typeof MutationObserver !== "undefined" && doc.body) {
      observer = new MutationObserver(scheduleReconcile);
      observer.observe(doc.body, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: [
          "data-state",
          "data-se-pb-icon",
          "data-se-pb-tone",
          "data-se-gm",
        ],
      });
    }
    reconcileAll(doc);
  };

  const onCacheUpdate = () => scheduleReconcile();
  window.addEventListener(UNIFIDECK_CACHE_UPDATED_EVENT, onCacheUpdate);
  attach();
  // Desktop window may appear shortly after plugin init on cold Steam boot.
  attachTimer = setInterval(attach, 3000);

  return () => {
    window.removeEventListener(UNIFIDECK_CACHE_UPDATED_EVENT, onCacheUpdate);
    if (attachTimer) clearInterval(attachTimer);
    detach();
  };
}
