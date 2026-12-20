/**
 * Our download queue, written as Steam download rows. Pure.
 *
 * Steam's Downloads page, its top-bar download indicator, the footer hint and
 * the game page's download bar all read ONE store. `store-shim.ts` merges the
 * result of these functions into that store, so every one of those surfaces
 * draws our downloads with Steam's own components.
 *
 * Rules (docs/feasibility/steam-downloads-page.md):
 *  - Steam keeps the hero (the big "now downloading" header) whenever it is
 *    downloading something itself. Ours take it only while Steam is idle.
 *  - Queue order: [hero] + interleaved Up Next (defaults to Steam's queue
 *    followed by ours, and preserves any drag-and-drop interleaving across
 *    Steam and Unifideck rows).
 *  - A paused item of ours is "Unscheduled" (`queue_index` -1).
 *  - Finished installs are "Completed" with `buildid` 0, which keeps them out
 *    of the list Steam saves to its own storage (`UpdateRecentlyCompleted`
 *    skips build 0).
 *  - Remote clients are never touched (callers merge only the local key).
 */
import type { DownloadItem, DownloadQueueInfo } from "../../../types/downloads";
import {
  CONTENT_TYPE_COUNT,
  STAGE_COUNT,
  Stage,
  type NativeDownloads,
  type SteamDownloadItem,
  type SteamDownloadOverview,
  type SteamHistorySample,
  type StageProgress,
  type UpdateTypeInfo,
} from "./steam-types";

const MIB = 1024 * 1024;
/** Graph length when Steam has not told us its own (it sends 60 or more). */
const DEFAULT_HISTORY_LEN = 60;

export interface FeedInput {
  ours: DownloadQueueInfo | null;
  /** Shortcut appid of one of our items; null when it has no shortcut yet. */
  appIdOf: (item: DownloadItem) => number | null;
  native: NativeDownloads;
  /** Speed samples of our hero, oldest first (`rate-history.ts`). */
  samples: SteamHistorySample[];
  peakBps: number;
  /** User-chosen interleaved Up Next order (appids of non-hero queued Steam
   *  and Unifideck rows). Absent/empty defaults to Steam's queue then ours. */
  interleavedOrder?: readonly number[];
}

/** What a row on Steam's page is, when it is one of ours. */
export interface OurRow {
  item: DownloadItem;
  appid: number;
  kind: "hero" | "running" | "queued" | "paused" | "completed";
  queueIndex: number;
}

export interface Layout {
  rows: OurRow[];
  /** Our row in Steam's hero, or null when Steam (or nobody) has it. */
  hero: OurRow | null;
  /** Steam's queue indices are shifted by this many (1 when ours is hero). */
  nativeShift: number;
  /** Steam's own queued items, in order (their appids). */
  nativeQueue: number[];
  /** True when Steam is actively transferring one of its own apps in slot 0. */
  steamBusy: boolean;
  /** Starting `queue_index` of Up Next (1 when a hero occupies slot 0, else 0). */
  upNextStart: number;
  /** Merged Up Next order across Steam and Unifideck (appids, excluding hero). */
  upNextOrder: number[];
  /** Exact merged `queue_index` for each queued Steam appid. */
  nativeQueueIndices: Record<number, number>;
  suspended: boolean;
}

// ── layout ────────────────────────────────────────────────

/** Steam is moving bytes for one of its own apps. A paused Steam download
 *  does not count: the hero is the head of the queue (Steam's page draws
 *  `QueuedTransfers[0]`), and a running download of ours belongs there more
 *  than a paused one of Steam's. */
function nativeActive(native: NativeDownloads, ours: Set<number>): boolean {
  const ov = native.overview;
  const app = ov?.update_appid ?? 0;
  return app !== 0 && !ours.has(app) && !ov?.paused;
}

function nativeQueued(native: NativeDownloads, ours: Set<number>): number[] {
  return (native.items ?? [])
    .filter((i) => !ours.has(i.appid) && i.queue_index >= 0 && !i.deferred_time)
    .sort((a, b) => a.queue_index - b.queue_index)
    .map((i) => i.appid);
}

/** Which of our items go where on Steam's page. */
export function layout(input: FeedInput): Layout {
  const { ours, appIdOf, native } = input;
  const suspended = ours?.suspended === true;
  const withApp = (item: DownloadItem) => {
    const appid = appIdOf(item);
    return appid == null ? null : { item, appid };
  };
  const present = <T>(v: T | null): v is T => v != null;
  const running = (ours?.active ?? (ours?.current ? [ours.current] : []))
    .map(withApp)
    .filter(present);
  const pending = (ours?.queued ?? []).map(withApp).filter(present);
  const queued = pending.filter((p) => p.item.status !== "paused");
  const paused = pending.filter((p) => p.item.status === "paused");
  const inQueue = new Set([...running, ...pending].map((p) => p.appid));
  const completed = (ours?.finished ?? [])
    .filter((i) => i.status === "complete")
    .map(withApp)
    .filter(present)
    .filter((p) => !inQueue.has(p.appid));

  const ourIds = new Set([...inQueue, ...completed.map((p) => p.appid)]);
  const steamBusy = nativeActive(native, ourIds);
  const nativeQueue = nativeQueued(native, ourIds);
  // Paused-all with nothing running: Steam shows the head of its queue as a
  // paused hero, so ours does the same, unless Steam has a queue of its own
  // to head.
  const heroPick =
    running[0] ??
    (suspended && nativeQueue.length === 0 ? queued[0] : undefined);
  const heroIsOurs = !steamBusy && heroPick != null;

  const rows: OurRow[] = [];
  let hero: OurRow | null = null;
  const nativeQueueIndices: Record<number, number> = {};
  let nativeUpNext: number[];
  let upNextStart: number;

  if (heroIsOurs && heroPick) {
    hero = { ...heroPick, kind: "hero", queueIndex: 0 };
    rows.push(hero);
    nativeUpNext = nativeQueue;
    upNextStart = 1;
  } else if (nativeQueue.length > 0) {
    nativeQueueIndices[nativeQueue[0]] = 0;
    nativeUpNext = nativeQueue.slice(1);
    upNextStart = 1;
  } else {
    nativeUpNext = [];
    upNextStart = 0;
  }

  const ourUpNext = [
    ...running
      .filter((r) => !hero || r.appid !== hero.appid)
      .map((r) => ({ ...r, kind: "running" as const })),
    ...queued
      .filter((q) => !hero || q.appid !== hero.appid)
      .map((q) => ({ ...q, kind: "queued" as const })),
  ];
  const ourUpNextById = new Map(ourUpNext.map((r) => [r.appid, r]));
  const validUpNext = new Set<number>([
    ...nativeUpNext,
    ...ourUpNext.map((r) => r.appid),
  ]);

  const upNextOrder: number[] = [];
  const seen = new Set<number>();
  for (const id of input.interleavedOrder ?? []) {
    if (validUpNext.has(id) && !seen.has(id)) {
      seen.add(id);
      upNextOrder.push(id);
    }
  }
  for (const id of nativeUpNext) {
    if (!seen.has(id)) {
      seen.add(id);
      upNextOrder.push(id);
    }
  }
  for (const r of ourUpNext) {
    if (!seen.has(r.appid)) {
      seen.add(r.appid);
      upNextOrder.push(r.appid);
    }
  }

  upNextOrder.forEach((id, pos) => {
    const queueIndex = upNextStart + pos;
    const oursRow = ourUpNextById.get(id);
    if (oursRow) {
      rows.push({ ...oursRow, queueIndex });
    } else {
      nativeQueueIndices[id] = queueIndex;
    }
  });
  for (const p of paused) rows.push({ ...p, kind: "paused", queueIndex: -1 });
  for (const c of completed) {
    rows.push({ ...c, kind: "completed", queueIndex: -1 });
  }
  return {
    rows,
    hero,
    nativeShift: hero ? 1 : 0,
    nativeQueue,
    steamBusy,
    upNextStart,
    upNextOrder,
    nativeQueueIndices,
    suspended,
  };
}

/**
 * Compute the new interleaved Up Next order after moving `appid` (Steam or
 * Unifideck, including an Unscheduled item entering Up Next) to `targetIdx`.
 */
export function reorderInterleaved(
  lay: Layout,
  appid: number,
  targetIdx: number,
): number[] {
  const rest = lay.upNextOrder.filter((id) => id !== appid);
  if (targetIdx < lay.upNextStart) return rest;
  const pos = Math.max(0, Math.min(targetIdx - lay.upNextStart, rest.length));
  rest.splice(pos, 0, appid);
  return rest;
}

/**
 * Re-fill the slots occupied by `subsetOrder`'s items in `interleaved` with
 * `subsetOrder` in its new relative order, leaving every other item in place.
 * Used when Steam or our QAM reorders its own queue outside `SetQueueIndex`.
 */
export function applySlotOrder(
  interleaved: readonly number[],
  subsetOrder: readonly number[],
): number[] {
  if (interleaved.length === 0 || subsetOrder.length <= 1) {
    return [...interleaved];
  }
  const subsetSet = new Set(subsetOrder);
  const inInterleaved = subsetOrder.filter((id) => interleaved.includes(id));
  let cursor = 0;
  return interleaved.map((id) =>
    subsetSet.has(id) && cursor < inInterleaved.length
      ? inInterleaved[cursor++]
      : id,
  );
}

// ── rows ──────────────────────────────────────────────────

function emptyStage(): StageProgress {
  return {
    bytes_in_progress: 0,
    bytes_total: 0,
    estimated_time_remaining_sec: -1,
  };
}

function etaOf(item: DownloadItem): number {
  return item.eta_seconds > 0 ? Math.round(item.eta_seconds) : -1;
}

function percentOf(item: DownloadItem): number {
  const pct = Number(item.progress_percent) || 0;
  return Math.max(0, Math.min(100, Math.floor(pct)));
}

/**
 * Steam's `overall_percent_complete`: how much of the game is written to
 * disk. Steam's hero draws "Installing files" from it, apart from the
 * download bar (which reads the Download stage's bytes). Measured from the
 * install folder by the backend (`disk_percent`); without that, the
 * download percentage is the best estimate.
 */
export function installPercentOf(item: DownloadItem): number {
  const disk = item.disk_percent;
  if (typeof disk === "number" && Number.isFinite(disk)) {
    return Math.max(0, Math.min(100, Math.floor(disk)));
  }
  return percentOf(item);
}

/**
 * Bytes done and total. Some store CLIs report only a percentage (legendary
 * for Epic), so with a known total the bytes done are derived from it:
 * Steam's bars are drawn from bytes, and would otherwise sit at 0. With no
 * total there is nothing to derive from, and sizes read 0.
 */
function bytesOf(item: DownloadItem): [number, number] {
  const total = Number(item.total_bytes) || 0;
  if (total <= 0) return [0, 0];
  const reported = Number(item.downloaded_bytes) || 0;
  const fromPercent = Math.round((total * percentOf(item)) / 100);
  return [
    Math.min(Math.max(reported, reported > 0 ? 0 : fromPercent), total),
    total,
  ];
}

/** Steam's per-stage progress for one of our items. */
export function stagesOf(item: DownloadItem, done = false): StageProgress[] {
  const stages = Array.from({ length: STAGE_COUNT }, emptyStage);
  const [got, total] = bytesOf(item);
  const eta = etaOf(item);
  if (done) {
    stages[Stage.Download] = {
      bytes_in_progress: total,
      bytes_total: total,
      estimated_time_remaining_sec: 0,
    };
    return stages;
  }
  const phase = item.download_phase;
  const downloaded = {
    bytes_in_progress: total,
    bytes_total: total,
    estimated_time_remaining_sec: 0,
  };
  switch (phase) {
    case "verifying":
      stages[Stage.Download] = downloaded;
      stages[Stage.VerifyingStaged] = {
        bytes_in_progress: got,
        bytes_total: total,
        estimated_time_remaining_sec: eta,
      };
      break;
    case "extracting":
      stages[Stage.Download] = downloaded;
      stages[Stage.Copying] = {
        bytes_in_progress: got,
        bytes_total: total,
        estimated_time_remaining_sec: eta,
      };
      break;
    case "preparing":
    case "finalizing":
      stages[Stage.Download] = downloaded;
      stages[Stage.Committing] = {
        bytes_in_progress: 0,
        bytes_total: 1,
        estimated_time_remaining_sec: -1,
      };
      break;
    default:
      stages[Stage.Download] = {
        bytes_in_progress: got,
        bytes_total: total,
        estimated_time_remaining_sec: eta,
      };
  }
  return stages;
}

function typeInfo(item: DownloadItem, done: boolean): UpdateTypeInfo[] {
  const content: UpdateTypeInfo = {
    has_update: true,
    completed: done,
    progress: stagesOf(item, done),
    overall_percent_complete: done ? 100 : installPercentOf(item),
    overall_estimated_time_remaining_sec: done ? 0 : etaOf(item),
  };
  const none = (): UpdateTypeInfo => ({
    has_update: false,
    completed: false,
    progress: Array.from({ length: STAGE_COUNT }, emptyStage),
    overall_percent_complete: 0,
    overall_estimated_time_remaining_sec: -1,
  });
  return [content, ...Array.from({ length: CONTENT_TYPE_COUNT - 1 }, none)];
}

/** Steam download row for one of our rows. */
export function steamItemOf(
  row: OurRow,
  suspended: boolean,
): SteamDownloadItem {
  const done = row.kind === "completed";
  const end = Number(row.item.end_time) || 0;
  return {
    appid: row.appid,
    active: row.kind === "hero",
    paused:
      row.kind === "paused" ||
      (row.kind === "hero" && suspended && row.item.status !== "running"),
    completed: done,
    deferred_time: 0,
    queue_index: row.queueIndex,
    update_result: 0,
    update_error: "",
    completed_time: done ? Math.floor(end) : 0,
    // Build 0 keeps a completed row out of Steam's saved "recently
    // completed" list; harmless on the others.
    buildid: 0,
    target_buildid: 0,
    launch_on_completion: false,
    update_type_info: typeInfo(row.item, done),
  };
}

/** Steam's local item list with ours merged in. */
export function mergeItems(
  nativeItems: SteamDownloadItem[] | undefined,
  lay: Layout,
): SteamDownloadItem[] {
  const ourIds = new Set(lay.rows.map((r) => r.appid));
  const native = (nativeItems ?? []).filter((i) => !ourIds.has(i.appid));
  const mapped = native.map((i) => {
    if (i.queue_index < 0) return i;
    const assigned = lay.nativeQueueIndices[i.appid];
    const queue_index =
      assigned !== undefined ? assigned : i.queue_index + lay.nativeShift;
    return queue_index === i.queue_index ? i : { ...i, queue_index };
  });
  return [...mapped, ...lay.rows.map((r) => steamItemOf(r, lay.suspended))];
}

// ── hero ──────────────────────────────────────────────────

/**
 * Every `update_state` Steam's hero knows. The hero looks the state up in a
 * fixed table (`XZ[update_state].network`), so any other string crashes
 * Steam's whole Downloads page (measured 2026-12-02 with "Committing").
 */
export const STEAM_UPDATE_STATES = [
  "None",
  "Starting",
  "Validating",
  "Preallocating",
  "Downloading",
  "Updating",
  "Preloading",
  "Patching",
  "Unpacking",
  "Installing",
  "Verifying",
  "Finalizing",
  "Stopping",
  "Transferring",
  "Hosting",
  "WaitingForPrevious",
  "Paused",
] as const;
export type SteamUpdateState = (typeof STEAM_UPDATE_STATES)[number];

const STATE_BY_PHASE: Record<string, SteamUpdateState> = {
  downloading: "Downloading",
  starting: "Starting",
  verifying: "Verifying",
  extracting: "Unpacking",
  // Prefix setup: Steam's "Installing" (disk label only, no network label).
  preparing: "Installing",
  finalizing: "Finalizing",
  manual: "Installing",
};

/** `update_state` for our hero. */
export function stateOf(item: DownloadItem, paused: boolean): SteamUpdateState {
  if (paused) return "Paused";
  return STATE_BY_PHASE[item.download_phase ?? "downloading"] ?? "Downloading";
}

/** Phases in which bytes are actually moving. Outside them the backend's
 *  last rate is stale (it stops reporting), so it reads 0. */
const TRANSFER_PHASES = new Set(["downloading", "verifying", "extracting"]);

function moving(item: DownloadItem): boolean {
  return (
    item.status === "running" &&
    TRANSFER_PHASES.has(item.download_phase ?? "downloading")
  );
}

/** Network and disk rate of an item, bytes/s. */
export function ratesOf(item: DownloadItem): { net: number; disk: number } {
  if (!moving(item)) return { net: 0, disk: 0 };
  return {
    net: Math.max(0, Math.round((Number(item.speed_mbps) || 0) * MIB)),
    disk: Math.max(0, Math.round((Number(item.disk_mbps) || 0) * MIB)),
  };
}

/** Steam's local overview, with ours as the hero when the layout says so. */
export function mergeOverview(
  native: SteamDownloadOverview | undefined,
  lay: Layout,
  peakBps: number,
): SteamDownloadOverview | undefined {
  const hero = lay.hero;
  if (!native || !hero) return native;
  const item = hero.item;
  const paused = lay.suspended && item.status !== "running";
  const { net: rate, disk } = ratesOf(item);
  return {
    ...native,
    update_appid: hero.appid,
    update_state: stateOf(item, paused),
    paused,
    update_is_install: !item.is_update,
    update_start_time: Math.floor(Number(item.start_time) || 0),
    update_network_bytes_per_second: Math.round(rate),
    update_peak_network_bytes_per_second: Math.round(Math.max(peakBps, rate)),
    update_disc_bytes_per_second: Math.round(disk),
    progress: stagesOf(item),
    overall_percent_complete: installPercentOf(item),
    overall_estimated_time_remaining_sec: etaOf(item),
  };
}

/** Steam's speed graph, with our hero's samples when ours is the hero. */
export function mergeHistory(
  native: SteamHistorySample[] | undefined,
  lay: Layout,
  samples: SteamHistorySample[],
): SteamHistorySample[] | undefined {
  if (!lay.hero) return native;
  const len = native?.length || DEFAULT_HISTORY_LEN;
  const recent = samples.slice(-len);
  const pad: SteamHistorySample[] = Array.from(
    { length: len - recent.length },
    () => ({
      appid: 0,
      rt_sample_time: 0,
      disc_bytes_per_second: 0,
      network_bytes_per_second: 0,
      is_upload: false,
    }),
  );
  return [...pad, ...recent];
}
