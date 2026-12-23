/**
 * BackgroundSyncHud — unobtrusive bottom-right progress pill on Desktop Steam
 * (Millennium) driven by the boot-time `syncStore` singleton.
 *
 * When a user starts a SteamGridDB artwork fetch or library sync and closes
 * the Unifideck configure menu, this floating pill keeps live progress,
 * current game, percentage, and a quick Cancel action visible on top of
 * Steam's library window, then briefly confirms completion before hiding.
 *
 * Completely inert outside Millennium (SteamOS / Decky).
 */
import type { DownloadSnapshot } from "../../stores/download-store";
import {
  describeDownload,
  formatEta,
} from "../../components/downloads/download-progress-text";
import i18n from "i18next";

import { syncStore, type SyncSnapshot } from "../../stores/sync-store";
import { desktopMainWindow } from "./kit";

const HUD_ID = "unifideck-bg-sync-hud";
const STYLE_ID = "unifideck-bg-sync-hud-style";
const TERMINAL_STATUSES = new Set(["idle", "complete", "error", "cancelled"]);
const DONE_LINGER_MS = 4000;

export const BACKGROUND_SYNC_HUD_CSS = `
#${HUD_ID} {
  position: fixed;
  inset: auto;
  margin: 0;
  overflow: visible;
  inset-inline-end: 16px;
  bottom: 48px;
  z-index: 2147483647;
  width: 296px;
  max-width: calc(100vw - 32px);
  padding: 10px 12px;
  border-radius: var(--se-radius-lg, 10px);
  background: var(--se-surface, rgba(23, 26, 33, 0.94));
  color: var(--se-text-strong, #f3f4f6);
  border: 1px solid var(--se-hairline, rgba(255, 255, 255, 0.14));
  box-shadow: var(--se-shadow-pop, 0 8px 28px rgba(0, 0, 0, 0.45));
  backdrop-filter: blur(12px);
  font-family: var(--se-font, system-ui, -apple-system, sans-serif);
  font-size: 12px;
  line-height: 1.35;
  box-sizing: border-box;
  user-select: none;
}
#${HUD_ID}[data-state="stopped"] .ud-hud-track,
#${HUD_ID}[data-state="stopped"] .ud-hud-meta {
  display: none;
}
#${HUD_ID} [hidden] { display: none !important; }
#${HUD_ID} .ud-hud-sync, #${HUD_ID} .ud-hud-download {
  cursor: pointer;
}
#${HUD_ID} .ud-hud-download {
  width: 100%;
  text-align: start;
  color: inherit;
  background: transparent;
  border: 0;
  font: inherit;
  padding: 4px 0;
  overflow-wrap: anywhere;
  white-space: pre-line;
}
#${HUD_ID} .ud-hud-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
#${HUD_ID} .ud-hud-title {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-weight: 600;
}
#${HUD_ID} .ud-hud-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: 0 0 auto;
  background: var(--se-accent, #f59e0b);
}
#${HUD_ID}[data-state="done"] .ud-hud-dot {
  background: #4ade80;
}
#${HUD_ID} .ud-hud-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
#${HUD_ID} .ud-hud-cancel {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--se-text-muted, rgba(255, 255, 255, 0.7));
  cursor: pointer;
  padding: 2px 6px;
  border-radius: var(--se-radius-sm, 4px);
  font-size: 12px;
  line-height: 1;
  flex: 0 0 auto;
}
#${HUD_ID} .ud-hud-cancel:hover {
  background: var(--se-chip-hover, rgba(255, 255, 255, 0.12));
  color: var(--se-text-strong, #ffffff);
}
#${HUD_ID} .ud-hud-track {
  width: 100%;
  height: 4px;
  margin-top: 7px;
  border-radius: 999px;
  background: var(--se-white-12, rgba(255, 255, 255, 0.14));
  overflow: hidden;
}
#${HUD_ID} .ud-hud-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--se-accent, #f59e0b);
  transition: width 0.25s ease;
}
#${HUD_ID}[data-state="done"] .ud-hud-fill {
  background: #4ade80;
}
#${HUD_ID} .ud-hud-meta {
  margin-top: 5px;
  font-size: 11px;
  color: var(--se-text-muted, rgba(255, 255, 255, 0.72));
  display: flex;
  justify-content: space-between;
  gap: 8px;
}
`;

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

export interface HudViewModel {
  visible: boolean;
  done: boolean;
  label: string;
  counter: string;
  pct: number;
  barWidthPct: number;
  cancelling: boolean;
}

/** Derive display fields for the floating background sync HUD. */
export function buildHudViewModel(
  snapshot: SyncSnapshot,
  showDone: boolean,
): HudViewModel {
  const progress = snapshot.progress;
  const hasLive = progress != null && !TERMINAL_STATUSES.has(progress.status);
  if (!snapshot.isSyncing) {
    const cancelled = progress?.status === "cancelled";
    const failed =
      progress?.status === "error" || snapshot.failedStores.length > 0;
    const complete = progress?.status === "complete" && !failed;
    return {
      // Phase events can precede the final poll. Wait for a known outcome.
      visible: showDone && (complete || cancelled || failed),
      done: true,
      label: cancelled
        ? i18n.t("storeConnections.cancelled")
        : failed
        ? i18n.t("storeConnections.failed")
        : i18n.t("sync.completed"),
      counter:
        (progress?.artwork_total ?? 0) > 0
          ? i18n.t("librarySync.artworkDownloaded", {
              synced: progress?.artwork_synced ?? 0,
              total: progress?.artwork_total ?? 0,
            })
          : "",
      pct: complete ? 100 : 0,
      barWidthPct: complete ? 100 : 0,
      cancelling: false,
    };
  }

  const artTotal =
    progress?.status === "artwork" ? progress?.artwork_total ?? 0 : 0;
  const artSynced = hasLive ? progress?.artwork_synced ?? 0 : 0;
  const pct = hasLive
    ? Math.max(0, Math.min(100, Math.round(progress.progress_percent ?? 0)))
    : 0;

  const label =
    hasLive && progress?.current_game?.label
      ? i18n.t(progress.current_game.label, progress.current_game.values ?? {})
      : i18n.t(artTotal ? "steamGridDB.fetching" : "librarySync.syncing");

  const counter = snapshot.isCancelling
    ? i18n.t("librarySync.cancelling", "Cancelling…")
    : artTotal > 0
    ? i18n.t("librarySync.artworkDownloaded", {
        synced: artSynced,
        total: artTotal,
      })
    : progress?.total_games && hasLive
    ? i18n.t("librarySync.gamesSynced", {
        synced: progress.synced_games,
        total: progress.total_games,
      })
    : "";

  return {
    visible: true,
    done: false,
    label,
    counter,
    pct,
    barWidthPct: hasLive ? pct : 14,
    cancelling: snapshot.isCancelling,
  };
}

/**
 * Mount the floating background sync progress pill on Desktop Steam.
 * Returns a cleanup callback for `teardown.ts`.
 */
export function startBackgroundSyncHud(
  downloads?: {
    getSnapshot(): DownloadSnapshot;
    subscribe(fn: () => void): () => void;
  },
  open?: (tab: "settings" | "downloads") => void,
): () => void {
  const isMillennium = Boolean(
    (window as unknown as { MILLENNIUM_API?: unknown }).MILLENNIUM_API,
  );
  if (!isMillennium) return () => {};

  let sample: { phase: string; count: number; time: number } | undefined;
  let wasSyncing = false;
  let showDone = false;
  let doneTimer: ReturnType<typeof setTimeout> | null = null;
  let currentDoc: Document | null = null;

  const clearDoneTimer = () => {
    if (doneTimer) {
      clearTimeout(doneTimer);
      doneTimer = null;
    }
  };

  const removeHud = (doc: Document | null) => {
    if (!doc) return;
    doc.getElementById(HUD_ID)?.remove();
  };

  const ensureStyle = (doc: Document) => {
    if (!doc.head || doc.getElementById(STYLE_ID)) return;
    const style = doc.createElement("style");
    style.id = STYLE_ID;
    style.textContent = BACKGROUND_SYNC_HUD_CSS;
    doc.head.appendChild(style);
  };

  const ensureHudElement = (doc: Document): HTMLElement | null => {
    if (!doc.body) return null;
    let el = doc.getElementById(HUD_ID);
    if (el) return el;
    ensureStyle(doc);
    el = doc.createElement("div");
    el.id = HUD_ID;
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
    el.innerHTML =
      '<div class="ud-hud-sync"><div class="ud-hud-row">' +
      '<div class="ud-hud-title"><span class="ud-hud-dot"></span><span class="ud-hud-label"></span></div>' +
      '<button type="button" class="ud-hud-cancel" aria-label="Cancel">×</button>' +
      "</div>" +
      '<div class="ud-hud-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">' +
      '<div class="ud-hud-fill"></div>' +
      "</div>" +
      '<div class="ud-hud-meta"><span class="ud-hud-counter"></span><span class="ud-hud-pct"></span></div></div>' +
      '<button type="button" class="ud-hud-download" hidden></button>';
    el.querySelector(".ud-hud-sync")?.addEventListener("click", () =>
      open?.("settings"),
    );
    el.querySelector(".ud-hud-download")?.addEventListener("click", () =>
      open?.("downloads"),
    );

    const cancelBtn = el.querySelector<HTMLButtonElement>(".ud-hud-cancel");
    cancelBtn?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (!syncStore.getSnapshot().isSyncing) {
        showDone = false;
        clearDoneTimer();
        removeHud(doc);
        return;
      }
      void syncStore.cancel();
    });
    doc.body.appendChild(el);
    return el;
  };

  const render = () => {
    const snap = syncStore.getSnapshot();
    if (snap.isSyncing) {
      wasSyncing = true;
      showDone = false;
      clearDoneTimer();
    } else if (wasSyncing) {
      wasSyncing = false;
      showDone = true;
      clearDoneTimer();
      doneTimer = setTimeout(() => {
        doneTimer = null;
        showDone = false;
        render();
      }, DONE_LINGER_MS);
    }

    const doc = getDesktopDocument();
    if (currentDoc && currentDoc !== doc) {
      removeHud(currentDoc);
      currentDoc.getElementById(STYLE_ID)?.remove();
    }
    currentDoc = doc;
    if (!doc) return;

    const vm = buildHudViewModel(snap, showDone);
    const active = downloads?.getSnapshot().queue?.active ?? [];
    if (!vm.visible && !active.length) {
      removeHud(doc);
      return;
    }

    const el = ensureHudElement(doc);
    if (!el) return;
    // A manual popover stays above Steam's stacking contexts without taking
    // focus or closing when Settings is dismissed. Older CEF uses fixed CSS.
    if (el.showPopover && !el.matches(":popover-open")) {
      el.setAttribute("popover", "manual");
      try {
        el.showPopover();
      } catch {
        el.removeAttribute("popover");
      }
    }
    el.setAttribute(
      "data-state",
      !vm.done ? "active" : vm.pct === 100 ? "done" : "stopped",
    );

    el.querySelector<HTMLElement>(".ud-hud-sync")!.hidden = !vm.visible;
    const download = el.querySelector<HTMLButtonElement>(".ud-hud-download")!;
    download.hidden = !active.length;
    if (active.length) {
      download.textContent = active
        .map((item) => {
          const detail = describeDownload(item, i18n.t.bind(i18n));
          const amount = detail.indeterminate
            ? detail.detail
            : [detail.pct + "%", detail.rate].filter(Boolean).join(" · ");
          return [item.game_title, detail.label, amount]
            .filter(Boolean)
            .join(" · ");
        })
        .join("\n");
    }
    const values = snap.progress?.current_game?.values;
    const count = Number(values?.synced);
    const remaining = Number(values?.total) - count;
    if (!snap.isSyncing || !Number.isFinite(remaining) || remaining <= 0) {
      sample = undefined;
    } else {
      const phase = snap.progress!.current_game.label;
      const now = Date.now();
      if (!sample || sample.phase !== phase || count < sample.count)
        sample = { phase, count, time: now };
      const delta = count - sample.count;
      const seconds = (now - sample.time) / 1000;
      vm.counter = i18n.t("librarySync.remaining", { count: remaining });
      if (delta > 0 && seconds >= 3)
        vm.counter +=
          " · " +
          i18n.t("downloadsTab.etaLabel", {
            eta: formatEta(Math.ceil((remaining * seconds) / delta)),
          });
    }
    const labelEl = el.querySelector<HTMLElement>(".ud-hud-label");
    if (labelEl) {
      labelEl.textContent = vm.label;
      labelEl.title = vm.label;
    }

    const counterEl = el.querySelector<HTMLElement>(".ud-hud-counter");
    if (counterEl) counterEl.textContent = vm.counter;

    const pctEl = el.querySelector<HTMLElement>(".ud-hud-pct");
    if (pctEl) pctEl.textContent = `${vm.pct}%`;

    const trackEl = el.querySelector<HTMLElement>(".ud-hud-track");
    if (trackEl) trackEl.setAttribute("aria-valuenow", String(vm.pct));

    const fillEl = el.querySelector<HTMLElement>(".ud-hud-fill");
    if (fillEl) fillEl.style.width = `${vm.barWidthPct}%`;

    const cancelBtn = el.querySelector<HTMLButtonElement>(".ud-hud-cancel");
    if (cancelBtn) {
      cancelBtn.disabled = !vm.done && vm.cancelling;
      cancelBtn.title = vm.done
        ? i18n.t("common.close")
        : i18n.t("librarySync.cancelSync");
      cancelBtn.setAttribute("aria-label", cancelBtn.title);
    }
  };

  const unsub = syncStore.subscribe(render);
  const stopDownloads = downloads?.subscribe(render);
  render();

  return () => {
    unsub();
    stopDownloads?.();
    clearDoneTimer();
    if (currentDoc) {
      removeHud(currentDoc);
      currentDoc.getElementById(STYLE_ID)?.remove();
      currentDoc = null;
    }
  };
}
