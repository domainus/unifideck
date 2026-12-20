/**
 * Steam's download actions, routed. Pure routing, no Steam access.
 *
 * Steam's rows act through `SteamClient.Downloads.*` with the row's appid.
 * For one of our rows the call is answered by our backend and NEVER reaches
 * Steam's native side: a shortcut appid must not enter Steam's download
 * queue (CLAUDE.md rule 9). For Steam's own rows the call goes through,
 * with the queue index translated back past our rows.
 *
 * Calls measured on the running client (2026-12-02):
 *   hero pause / resume        EnableAllDownloads(enable, clientId)
 *   row download icon          ResumeAppUpdate(appid, clientId)   ("start now")
 *   row X                      RemoveFromDownloadList(appid, clientId)
 *   drag in Up Next            SetQueueIndex(appid, index, clientId)
 */
import type { DownloadItem, DownloadQueueInfo } from "../../../types/downloads";
import { reorderInterleaved, type Layout, type OurRow } from "./feed";
import { LOCAL_CLIENT } from "./steam-types";

export interface DownloadRpc {
  pause(item: DownloadItem): Promise<unknown>;
  resume(item: DownloadItem, startNow: boolean): Promise<unknown>;
  setPaused(paused: boolean): Promise<unknown>;
  move(item: DownloadItem, index: number): Promise<unknown>;
  cancel(item: DownloadItem): Promise<unknown>;
  clearHistory(item: DownloadItem): Promise<unknown>;
}

export type Route =
  /** Ours: answered here, never passed to Steam. */
  | { kind: "ours"; run: () => Promise<unknown> }
  /** Steam's: pass to Steam with these arguments. */
  | { kind: "native"; args: unknown[] }
  /** Steam's, plus a side effect on ours (pause all). */
  | { kind: "both"; args: unknown[]; run: () => Promise<unknown> };

export interface RouteContext {
  layout: Layout;
  queue: DownloadQueueInfo | null;
  rpc: DownloadRpc;
  /** Asks the user before a cancel that discards partial files; resolves
   *  true to go ahead. Steam's own X keeps a download's progress, ours
   *  deletes it, so the press on Steam's page must ask like our panel does.
   *  Absent (tests): cancel without asking. */
  confirmCancel?: (item: DownloadItem) => Promise<boolean>;
  /** Persists a new interleaved Up Next order (across Steam + Unifideck)
   *  and triggers an immediate store refresh. */
  onReorder?: (nextOrder: number[]) => void;
  /** Pauses Steam's active download so a promoted Unifideck download can
   *  take the hero slot without Steam fighting for it. */
  pauseNativeForHero?: (client: unknown) => void;
}

const isLocal = (client: unknown) =>
  client === undefined || client === null || String(client) === LOCAL_CLIENT;

function rowOf(ctx: RouteContext, appid: unknown): OurRow | null {
  const n = Number(appid);
  if (!Number.isFinite(n)) return null;
  return ctx.layout.rows.find((r) => r.appid === n) ?? null;
}

const done = () => Promise.resolve();

/** Backend index in `ctx.queue.queued` for one of our items placed in
 *  `nextOrder`, preserving paused rows in the backend array. */
function backendIndexInOrder(
  ctx: RouteContext,
  appid: number,
  nextOrder: number[],
): number {
  const queued = ctx.layout.rows
    .filter((r) => r.kind === "queued")
    .sort((a, b) => a.queueIndex - b.queueIndex);
  if (queued.length === 0) return 0;
  const queuedIds = new Set(queued.map((r) => r.appid));
  let ahead = 0;
  for (const id of nextOrder) {
    if (id === appid) break;
    if (queuedIds.has(id)) ahead++;
  }
  const pos = Math.max(0, Math.min(ahead, queued.length - 1));
  const target = queued[pos].item.id;
  const all = ctx.queue?.queued ?? [];
  const at = all.findIndex((i) => i.id === target);
  return at < 0 ? 0 : at;
}

function startOursNow(ctx: RouteContext, row: OurRow, client: unknown): Route {
  return {
    kind: "ours",
    run: () => {
      if (ctx.layout.steamBusy) ctx.pauseNativeForHero?.(client);
      ctx.onReorder?.(reorderInterleaved(ctx.layout, row.appid, 0));
      return ctx.rpc.resume(row.item, true);
    },
  };
}

function routeOurQueueIndex(
  ctx: RouteContext,
  row: OurRow,
  idx: number,
  client: unknown,
): Route {
  const { rpc } = ctx;
  if (idx < 0) {
    return {
      kind: "ours",
      run: () => {
        ctx.onReorder?.(reorderInterleaved(ctx.layout, row.appid, -1));
        return rpc.pause(row.item);
      },
    };
  }
  if (idx === 0 && row.kind !== "hero") {
    return startOursNow(ctx, row, client);
  }
  if (row.kind === "paused") {
    const nextOrder = reorderInterleaved(ctx.layout, row.appid, idx);
    const to = backendIndexInOrder(ctx, row.appid, nextOrder);
    return {
      kind: "ours",
      run: () => {
        ctx.onReorder?.(nextOrder);
        return rpc.resume(row.item, false).then(() => rpc.move(row.item, to));
      },
    };
  }
  if (row.kind !== "queued") return { kind: "ours", run: done };
  const nextOrder = reorderInterleaved(ctx.layout, row.appid, idx);
  const to = backendIndexInOrder(ctx, row.appid, nextOrder);
  return {
    kind: "ours",
    run: () => {
      ctx.onReorder?.(nextOrder);
      return rpc.move(row.item, to);
    },
  };
}

/** Steam's own native `queue_index` for `steamAppId` after placing it in
 *  `nextOrder`, accounting for whether Steam owns slot 0. */
function nativeIndexInOrder(
  layout: Layout,
  steamAppId: number,
  nextOrder: number[],
): number {
  const nativeSet = new Set(layout.nativeQueue);
  const steamHasHero = !layout.hero && layout.nativeQueue.length > 0;
  let before = steamHasHero ? 1 : 0;
  for (const id of nextOrder) {
    if (id === steamAppId) break;
    if (nativeSet.has(id)) before++;
  }
  const last = Math.max(0, layout.nativeQueue.length - 1);
  return Math.max(0, Math.min(before, last));
}

function routeNativeQueueIndex(args: unknown[], ctx: RouteContext): Route {
  const steamAppId = Number(args[0]);
  const targetIdx = Number(args[1]);
  if (!Number.isFinite(steamAppId) || !Number.isFinite(targetIdx)) {
    return { kind: "native", args };
  }
  if (targetIdx < 0) {
    ctx.onReorder?.(reorderInterleaved(ctx.layout, steamAppId, -1));
    return { kind: "native", args };
  }
  if (targetIdx === 0) {
    ctx.onReorder?.(reorderInterleaved(ctx.layout, steamAppId, 0));
    const translated = [...args];
    translated[1] = 0;
    return { kind: "native", args: translated };
  }
  const nextOrder = reorderInterleaved(ctx.layout, steamAppId, targetIdx);
  ctx.onReorder?.(nextOrder);
  const translated = [...args];
  translated[1] = nativeIndexInOrder(ctx.layout, steamAppId, nextOrder);
  return { kind: "native", args: translated };
}

function routeOurs(
  method: string,
  args: unknown[],
  row: OurRow,
  ctx: RouteContext,
): Route {
  const { rpc } = ctx;
  switch (method) {
    case "PauseAppUpdate":
      return {
        kind: "ours",
        run: () => {
          ctx.onReorder?.(reorderInterleaved(ctx.layout, row.appid, -1));
          return rpc.pause(row.item);
        },
      };
    case "ResumeAppUpdate":
      return startOursNow(ctx, row, args[1]);
    case "QueueAppUpdate":
      return { kind: "ours", run: () => rpc.resume(row.item, false) };
    case "RemoveFromDownloadList":
      return {
        kind: "ours",
        run: async () => {
          if (row.kind === "completed") return rpc.clearHistory(row.item);
          if (ctx.confirmCancel && !(await ctx.confirmCancel(row.item))) return;
          ctx.onReorder?.(reorderInterleaved(ctx.layout, row.appid, -1));
          return rpc.cancel(row.item);
        },
      };
    case "SetQueueIndex":
      return routeOurQueueIndex(ctx, row, Number(args[1]), args[2]);
    case "MoveAppUpdateUp":
    case "MoveAppUpdateDown": {
      if (row.kind !== "queued") return { kind: "ours", run: done };
      const step = method === "MoveAppUpdateUp" ? -1 : 1;
      return routeOurQueueIndex(ctx, row, row.queueIndex + step, args[1]);
    }
    default:
      // SetLaunchOnUpdateComplete and anything newer: nothing of ours to do,
      // and it must not reach Steam with our appid.
      return { kind: "ours", run: done };
  }
}

/** Where a `SteamClient.Downloads[method](...args)` call goes. */
export function routeDownloadsCall(
  method: string,
  args: unknown[],
  ctx: RouteContext,
): Route {
  if (method === "EnableAllDownloads") {
    if (!isLocal(args[1])) return { kind: "native", args };
    const enable = Boolean(args[0]);
    return { kind: "both", args, run: () => ctx.rpc.setPaused(!enable) };
  }
  const row = rowOf(ctx, args[0]);
  if (row) return routeOurs(method, args, row, ctx);
  if (ctx.layout.rows.length > 0) {
    if (method === "SetQueueIndex" && isLocal(args[2])) {
      return routeNativeQueueIndex(args, ctx);
    }
    if (
      (method === "MoveAppUpdateUp" || method === "MoveAppUpdateDown") &&
      isLocal(args[1])
    ) {
      const steamAppId = Number(args[0]);
      const pos = ctx.layout.upNextOrder.indexOf(steamAppId);
      if (pos >= 0) {
        const step = method === "MoveAppUpdateUp" ? -1 : 1;
        const targetIdx = ctx.layout.upNextStart + pos + step;
        const nextOrder = reorderInterleaved(ctx.layout, steamAppId, targetIdx);
        ctx.onReorder?.(nextOrder);
      }
    }
    if (
      (method === "ResumeAppUpdate" ||
        method === "PauseAppUpdate" ||
        method === "RemoveFromDownloadList") &&
      isLocal(args[1])
    ) {
      const steamAppId = Number(args[0]);
      if (Number.isFinite(steamAppId)) {
        ctx.onReorder?.(reorderInterleaved(ctx.layout, steamAppId, -1));
      }
    }
  }
  return { kind: "native", args };
}
