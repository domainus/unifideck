/**
 * Our access to Steam's own modules, on either kind of Steam build.
 *
 *  - `webpack`: stable clients up to late 2026 (`window.webpackChunksteamui`).
 *  - `vite`: beta clients from late 2026, served as ES-module chunks, read
 *    through the module scopes Decky Loader v4 resolves (`DFLModules`).
 *
 * Every lookup of a Steam component, store or class map goes through here,
 * never through `@decky/ui`'s finders, so one place knows how Steam packs
 * its code. Lookups never throw; a miss is `null` (or `{}` for a class
 * map) and the caller turns its surface off and says so (see `health.ts`).
 *
 * Needles are readable strings (`#Loc_Tokens`, prop and method names,
 * assertion text), quote-neutral (see `needles.ts`), never minified
 * identifiers.
 */
import { CLASS_TABLES } from "./class-tables";
import { hasNeedles } from "./needles";
import { isClassMapObject } from "./shapes";
import * as vite from "./vite-backend";
import {
  exportsOf,
  factorySource,
  getWebpackRequire,
  valuesOf,
} from "./webpack-backend";

export type Backend = "webpack" | "vite";

/** Which kind of Steam build is running, or null when neither is readable
 *  (a Vite build without Decky Loader v4's module scopes). */
export function getBackend(): Backend | null {
  if (getWebpackRequire()) return "webpack";
  if (vite.hasViteScopes()) return "vite";
  return null;
}

/** "webpack", "vite" or "none", for log lines. */
export function backendName(): string {
  return getBackend() ?? "none";
}

/**
 * The first value `pick` accepts whose source holds every needle.
 *
 * On webpack the needles are matched against the whole module's factory
 * source and `pick` runs on each of its exports. On Vite there are no
 * modules to speak of, so the needles are matched against each
 * candidate's own source.
 */
export function findExportInModule<T>(
  needles: readonly string[],
  pick: (value: unknown) => value is T,
): T | null {
  const req = getWebpackRequire();
  if (req) {
    for (const id of Object.keys(req.m)) {
      if (!hasNeedles(factorySource(req, id), needles)) continue;
      const found = valuesOf(exportsOf(req, id)).find(pick);
      if (found !== undefined) return found;
    }
    return null;
  }
  for (const c of vite.findBySource(needles)) {
    if (pick(c.value)) return c.value;
  }
  return null;
}

/**
 * Webpack only: the exports object of the first module whose factory
 * source holds every needle and that has an export `pick` accepts (its
 * siblings are what callers want). Only matching modules are required, so
 * no unrelated module is instantiated. Null on Vite, where modules are not
 * units; callers there find values by own source instead.
 */
export function findModuleWithExport(
  needles: readonly string[],
  pick: (value: unknown) => boolean,
): Record<string, unknown> | null {
  const req = getWebpackRequire();
  if (!req) return null;
  for (const id of Object.keys(req.m)) {
    if (!hasNeedles(factorySource(req, id), needles)) continue;
    const exports = exportsOf(req, id);
    if (valuesOf(exports).some((v) => safePick(pick, v))) return exports;
  }
  return null;
}

function safePick(pick: (value: unknown) => boolean, v: unknown): boolean {
  try {
    return pick(v);
  } catch {
    return false;
  }
}

// ── class maps ────────────────────────────────────────────

/**
 * Class maps Decky ships for this Steam build (`window.DFL.*Classes`).
 * On Vite builds most CSS-module objects no longer exist at runtime, so
 * Decky keeps a per-build table (keyed by `window.CLSTAMP`); this reads
 * those tables as plain data.
 */
let cachedDflRef: Record<string, unknown> | null = null;
let cachedDflKeyCount = -1;
let cachedDflTables: Array<Record<string, string>> = [];

function deckyClassTables(): Array<Record<string, string>> {
  const dfl = (window as unknown as { DFL?: Record<string, unknown> }).DFL;
  if (!dfl || typeof dfl !== "object") return [];
  let keys: string[];
  try {
    keys = Object.keys(dfl);
  } catch {
    return [];
  }
  if (dfl === cachedDflRef && keys.length === cachedDflKeyCount) {
    return cachedDflTables;
  }
  const out: Array<Record<string, string>> = [];
  for (const k of keys) {
    if (!k.endsWith("Classes")) continue;
    let v: unknown;
    try {
      v = dfl[k];
    } catch {
      continue;
    }
    if (isClassMapObject(v)) out.push(v);
  }
  cachedDflRef = dfl;
  cachedDflKeyCount = keys.length;
  cachedDflTables = out;
  return out;
}

let cachedMilRef: Record<string, unknown> | null = null;
let cachedMilCount = -1;
let cachedMilTables: Array<Record<string, string>> = [];

function millenniumClassTables(): Array<Record<string, string>> {
  const mil = (
    window as unknown as { MILLENNIUM_API?: Record<string, unknown> }
  ).MILLENNIUM_API;
  if (!mil || typeof mil !== "object") return [];
  const rawMaps = Array.isArray(mil.millenniumClassMaps)
    ? (mil.millenniumClassMaps as unknown[])
    : [];
  const rawList = Array.isArray(mil.classMapList)
    ? (mil.classMapList as unknown[])
    : [];
  const count = rawMaps.length + rawList.length;
  if (mil === cachedMilRef && count === cachedMilCount) {
    return cachedMilTables;
  }
  const out: Array<Record<string, string>> = [];
  for (const m of rawMaps) {
    if (isClassMapObject(m)) out.push(m);
  }
  for (const m of rawList) {
    if (isClassMapObject(m)) out.push(m);
  }
  let keys: string[];
  try {
    keys = Object.keys(mil);
  } catch {
    keys = [];
  }
  for (const k of keys) {
    if (!k.endsWith("Classes")) continue;
    let v: unknown;
    try {
      v = mil[k];
    } catch {
      continue;
    }
    if (isClassMapObject(v)) out.push(v);
  }
  cachedMilRef = mil;
  cachedMilCount = count;
  cachedMilTables = out;
  return out;
}

/**
 * Our generated class tables (scripts/steam_classes/build_table.py): every
 * readable CSS-module key the last webpack build had, carried over to a
 * Vite build by matching CSS rules, merged with Decky's hand-built maps
 * (which also carry `composes:` partner classes). The table for the running build is the
 * newest one at or below `window.CLSTAMP` (class hashes are stable while a
 * stylesheet does not change, so a table carries forward).
 */
let ourTable: Array<Record<string, string>> | null = null;
let ourTableStamp: string | null = null;

export function ourClassTable(): Array<Record<string, string>> {
  const w = window as unknown as {
    CLSTAMP?: unknown;
    MILLENNIUM_API?: unknown;
  };
  const rawStamp = String(w.CLSTAMP ?? "");
  const stamp = rawStamp || (w.MILLENNIUM_API ? "millennium-latest" : "");
  if (ourTable && ourTableStamp === stamp) return ourTable;
  ourTableStamp = stamp;
  ourTable = [];
  let table: (typeof CLASS_TABLES)[number] | undefined;
  if (rawStamp) {
    const current = parseInt(rawStamp, 10);
    if (!Number.isFinite(current)) return ourTable;
    const usable = Object.keys(CLASS_TABLES)
      .map(Number)
      .filter((cl) => cl <= current)
      .sort((a, b) => b - a);
    table = usable.length ? CLASS_TABLES[usable[0]] : undefined;
  } else if (w.MILLENNIUM_API) {
    const newest = Object.keys(CLASS_TABLES)
      .map(Number)
      .sort((a, b) => b - a);
    table = newest.length ? CLASS_TABLES[newest[0]] : undefined;
  }
  for (const [keys, classes] of table?.maps ?? []) {
    const k = keys.split(" ");
    const v = classes.split("|");
    if (k.length !== v.length) continue;
    const map: Record<string, string> = {};
    k.forEach((key, i) => (map[key] = v[i]));
    ourTable.push(map);
  }
  return ourTable;
}

function matches(
  map: Record<string, unknown>,
  keys: readonly string[],
  exact: boolean,
): boolean {
  for (const k of keys) {
    const v = map[k];
    if (typeof v !== "string" || v === "") return false;
  }
  return !exact || Object.keys(map).length === keys.length;
}

/**
 * A CSS-module class map carrying every key in `keys`, or `{}`. With
 * `exact`, the map must carry those keys and no others (for small, generic
 * key sets such as `Container` / `Icon` / `Label`).
 *
 * Sources, in order: Steam's own class maps (webpack exports, or Vite
 * scope objects), then on Vite our generated table for this build, then
 * the per-build tables Decky ships.
 */
export function findClassMap(
  keys: readonly string[],
  exact = false,
): Record<string, string> {
  const req = getWebpackRequire();
  if (req) {
    for (const id of Object.keys(req.m)) {
      const exports = exportsOf(req, id);
      if (!keys.every((k) => typeof exports[k] === "string")) continue;
      if (exact && Object.keys(exports).length !== keys.length) continue;
      return exports as Record<string, string>;
    }
  } else {
    for (const c of vite.candidates()) {
      if (isClassMapObject(c.value) && matches(c.value, keys, exact)) {
        return c.value;
      }
    }
    for (const table of millenniumClassTables()) {
      if (matches(table, keys, exact)) return table;
    }
    for (const map of ourClassTable()) {
      if (matches(map, keys, exact)) return map;
    }
  }
  for (const table of deckyClassTables()) {
    if (matches(table, keys, exact)) return table;
  }
  return {};
}

export {
  isClassComponent,
  isForwardRef,
  isMemo,
  isFn,
  ownSource,
  src,
  REACT_FORWARD_REF,
  REACT_MEMO,
  type ForwardRefObject,
  type MemoObject,
  type AnyFn,
} from "./shapes";
export { hasNeedle, hasNeedles, referencesName } from "./needles";
export { getWebpackRequire, type WebpackRequire } from "./webpack-backend";
export * as viteModules from "./vite-backend";
export type { Candidate, RenderedComponent } from "./vite-backend";
