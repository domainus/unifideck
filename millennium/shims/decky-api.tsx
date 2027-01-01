/**
 * @decky/api compatibility shim for Millennium v3.
 *
 * Bridges Unifideck's frontend untouched onto Millennium:
 *   - `call(route, ...args)` talks to `unifideck-daemon` (running main.Plugin)
 *     preferring direct concurrent loopback `fetch()` and seamlessly falling
 *     back to Millennium's Lua `http.post` bridge if CSP blocks loopback fetch.
 *   - `definePlugin()` adapts Decky's `{ name, titleView, icon, content }`
 *     return shape to Millennium's `{ title, icon, content, titleView }` panel.
 *   - `routerHook` patches both Desktop (7) and GamePad (4) UI modes.
 *   - `toaster` delegates directly to `window.MILLENNIUM_API.toaster`.
 *   - `openFilePicker` renders a native-styled modal backed by `/fs/list`.
 */
import React, { useEffect, useState } from "react";
import {
  DialogButton,
  Focusable,
  showModal as safeShowModal,
} from "./decky-ui";

const PLUGIN_NAME = "unifideck";
const UI_MODE_GAMEPAD = 4;
const UI_MODE_DESKTOP = 7;

interface DaemonInfo {
  ok: boolean;
  url?: string;
  token?: string;
  pid?: number;
  error?: string;
}

interface MillenniumGlobal {
  Millennium?: {
    callServerMethod: (
      pluginName: string,
      methodName: string,
      args?: unknown,
    ) => Promise<unknown>;
  };
  routerHook?: {
    addPatch: (path: string, patch: unknown, uiMode?: number) => unknown;
    removePatch: (path: string, patch: unknown, uiMode?: number) => void;
    addRoute?: (path: string, component: unknown, props?: unknown) => void;
    removeRoute?: (path: string) => void;
  };
  toaster?: {
    toast: (data: Record<string, unknown>) => unknown;
  };
  ConfirmModal?: React.ComponentType<Record<string, unknown>>;
  showModal?: (node: React.ReactNode) => { Close?: () => void };
}

function getMillenniumApi(): MillenniumGlobal {
  return (
    (window as unknown as { MILLENNIUM_API?: MillenniumGlobal })
      .MILLENNIUM_API ?? {}
  );
}

function parseJsonMaybe<T>(raw: unknown): T {
  if (typeof raw === "string") {
    return JSON.parse(raw) as T;
  }
  return raw as T;
}

let cachedDaemon: DaemonInfo | null = null;
let daemonInfoInFlight: Promise<DaemonInfo> | null = null;
let directFetchRetryAt = 0;

const DIRECT_FETCH_COOLDOWN_MS = 15_000;
const DIRECT_FETCH_RETRY_DELAY_MS = 200;

function sleepMs(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function callLua(method: string, args: unknown[] = []): Promise<unknown> {
  const api = getMillenniumApi().Millennium;
  if (!api?.callServerMethod) {
    throw new Error("Millennium IPC is not available");
  }
  const raw = await api.callServerMethod(PLUGIN_NAME, method, args);
  return parseJsonMaybe(raw);
}

async function resolveDaemonInfo(forceRefresh = false): Promise<DaemonInfo> {
  if (cachedDaemon?.ok && !forceRefresh) {
    return cachedDaemon;
  }
  if (daemonInfoInFlight && !forceRefresh) {
    return daemonInfoInFlight;
  }
  const req = (callLua("get_daemon_info", []) as Promise<DaemonInfo>)
    .then((info) => {
      cachedDaemon = info?.ok ? info : null;
      return info;
    })
    .finally(() => {
      if (daemonInfoInFlight === req) {
        daemonInfoInFlight = null;
      }
    });
  daemonInfoInFlight = req;
  return req;
}

async function postDaemon(
  endpoint: "/rpc" | "/fs/list" | "/auth/launch",
  luaMethod: "rpc_call" | "fs_list" | "auth_launch",
  payload: Record<string, unknown>,
): Promise<unknown> {
  const serialized = JSON.stringify(payload);

  if (Date.now() >= directFetchRetryAt) {
    const info = await resolveDaemonInfo(false);
    if (info?.ok && info.url && info.token) {
      for (let attempt = 0; attempt < 2; attempt += 1) {
        const active = attempt === 0 ? info : await resolveDaemonInfo(true);
        if (!active?.ok || !active.url || !active.token) break;
        try {
          const resp = await fetch(`${active.url}${endpoint}`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Unifideck-Token": active.token,
            },
            body: serialized,
          });
          if (resp.status === 401 && attempt === 0) {
            cachedDaemon = null;
            continue;
          }
          directFetchRetryAt = 0;
          return await resp.json();
        } catch (err) {
          // On first attempt wait briefly and refresh daemon.json in case of
          // daemon restart / port rotation before falling back.
          if (attempt === 0) {
            cachedDaemon = null;
            await sleepMs(DIRECT_FETCH_RETRY_DELAY_MS);
            continue;
          }
          // Temporarily fall back to Lua HTTP bridge, then retry direct fetch
          // after cooldown so a brief daemon restart never permanently latches
          // slow serialized Lua IPC for the rest of the Steam session.
          console.warn(
            "[Unifideck/Millennium] Direct loopback fetch failed; temporarily falling back to Lua HTTP bridge:",
            err,
          );
          directFetchRetryAt = Date.now() + DIRECT_FETCH_COOLDOWN_MS;
        }
      }
    }
  }

  return callLua(luaMethod, [serialized]);
}

/** Decky-compatible RPC caller routed to Unifideck's local Python daemon. */
export async function call<
  TArgs extends unknown[] = unknown[],
  TReturn = unknown,
>(route: string, ...args: TArgs): Promise<TReturn> {
  const result = await postDaemon("/rpc", "rpc_call", {
    method: route,
    args,
  });
  return result as TReturn;
}

export interface DeckyPluginReturn {
  name?: string;
  title?: React.ReactNode;
  titleView?: React.ReactNode;
  icon: React.ReactNode;
  content: React.ReactNode;
  onDismount?: () => void;
  alwaysRender?: boolean;
}

/**
 * Scoped compatibility CSS for Desktop Steam themes (including Steam Enhanced's
 * Library Manager `.MillenniumDesktopSidebar[data-se-lmx]` rules).
 *
 * Uses an ID root (`#unifideck-millennium-root`) so Unifideck's compact icon
 * buttons, destructive Sign-out button, and multi-line action buttons are not
 * crushed or recolored by high-specificity `.DialogButton` rules while
 * inheriting the active theme's `--se-*` tokens everywhere else.
 */
export const MILLENNIUM_THEME_COMPAT_CSS = `
#unifideck-millennium-root {
  color: var(--se-text, inherit);
}
#unifideck-millennium-root .DialogButton {
  height: auto !important;
  min-height: var(--se-control-h, 34px) !important;
  line-height: 1.35 !important;
  padding-block: 6px !important;
}
#unifideck-millennium-root .unifideck-store-row-options {
  flex: 0 0 32px !important;
  width: 32px !important;
  min-width: 32px !important;
  max-width: 32px !important;
  height: 32px !important;
  min-height: 32px !important;
  padding: 0 !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
}
#unifideck-millennium-root .unifideck-store-auth-button {
  flex: 0 0 auto !important;
  width: fit-content !important;
  height: 32px !important;
  min-height: 32px !important;
  padding: 0 10px !important;
  line-height: 1 !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
}
#unifideck-millennium-root .unifideck-store-auth-button.connected {
  background: var(--se-danger, #d94141) !important;
  color: #ffffff !important;
  box-shadow: none !important;
}
#unifideck-millennium-root .unifideck-store-auth-button.connected:hover,
#unifideck-millennium-root .unifideck-store-auth-button.connected:focus {
  background: #ffffff !important;
  color: var(--se-danger, #d94141) !important;
}
#unifideck-millennium-root .unifideck-sgdb-progress {
  width: 100%;
  padding: 6px 8px;
  border-radius: var(--se-radius-md, 6px);
  background: var(--se-surface, rgba(255, 255, 255, 0.05));
  box-shadow: var(--se-edge, inset 0 0 0 1px rgba(255, 255, 255, 0.08));
}
#unifideck-millennium-root .unifideck-sgdb-progress-track {
  width: 100%;
  height: 5px;
  border-radius: var(--se-radius-pill, 999px);
  background: var(--se-selected, rgba(255, 255, 255, 0.14));
  overflow: hidden;
}
#unifideck-millennium-root .unifideck-sgdb-progress-fill {
  height: 100%;
  border-radius: inherit;
  background: var(--se-accent, #1a9fff);
  transition: width 0.25s ease;
}
`;

/** Adapt Decky's `definePlugin` return contract to Millennium's Desktop Sidebar. */
export function definePlugin(
  fn: () => DeckyPluginReturn | Promise<DeckyPluginReturn>,
): () => Promise<DeckyPluginReturn> {
  return async () => {
    installMillenniumUpdaterBridge();
    installMillenniumAuthLaunchBridge();
    if (navigator.platform.startsWith("Mac")) {
      Object.assign(window, {
        __UNIFIDECK_PREPARE_STEAM_RESTART__: async () => {
          try {
            const result = await call<[], { success: boolean }>(
              "prepare_steam_restart",
            );
            if (result.success) return true;
          } catch (error) {
            console.warn("[Unifideck] Cannot prepare Steam restart", error);
          }
          toaster.toast({
            title: "Unifideck",
            body: "Could not schedule a restart. Steam was left open.",
          });
          return false;
        },
      });
    }
    const result = await fn();
    return {
      ...result,
      title: result.title ?? result.name ?? "Unifideck",
      content: (
        <div
          id="unifideck-millennium-root"
          className="unifideck-millennium-root"
        >
          <style>{MILLENNIUM_THEME_COMPAT_CSS}</style>
          {result.content}
        </div>
      ),
    };
  };
}

function installMillenniumAuthLaunchBridge(): void {
  const win = window as unknown as {
    __UNIFIDECK_MILLENNIUM_AUTH_LAUNCH__?: (
      store: string,
      action: string,
    ) => Promise<{ success?: boolean; error?: string }>;
  };
  win.__UNIFIDECK_MILLENNIUM_AUTH_LAUNCH__ = async (
    store: string,
    action: string,
  ) => {
    const raw = await postDaemon("/auth/launch", "auth_launch", {
      store,
      action,
    });
    return (raw ?? { success: false, error: "Empty auth launch response" }) as {
      success?: boolean;
      error?: string;
    };
  };
}

type BackendListener = (...args: unknown[]) => void;

function installMillenniumUpdaterBridge(): void {
  const win = window as unknown as {
    DeckyBackend?: {
      call: (route: string, ...args: unknown[]) => Promise<unknown>;
      addEventListener: (event: string, listener: BackendListener) => void;
      removeEventListener: (event: string, listener: BackendListener) => void;
    };
  };
  if (win.DeckyBackend) return;

  const listeners = new Map<string, Set<BackendListener>>();
  const emit = (event: string, ...args: unknown[]) => {
    listeners.get(event)?.forEach((cb) => {
      try {
        cb(...args);
      } catch {
        // ignore listener errors
      }
    });
  };

  win.DeckyBackend = {
    addEventListener(event: string, listener: BackendListener) {
      let set = listeners.get(event);
      if (!set) {
        set = new Set();
        listeners.set(event, set);
      }
      set.add(listener);
    },
    removeEventListener(event: string, listener: BackendListener) {
      listeners.get(event)?.delete(listener);
    },
    async call(route: string, ...args: unknown[]) {
      if (route !== "utilities/install_plugin") {
        throw new Error(`Unsupported Millennium backend route: ${route}`);
      }
      const [assetUrl, pluginName, _version, sha256] = args as [
        string,
        string,
        string,
        string,
      ];
      const name = pluginName || "Unifideck";
      emit("loader/plugin_download_start", name);
      emit(
        "loader/plugin_download_info",
        20,
        "download_progress_info.download_zip",
      );
      try {
        const raw = (await call(
          "install_plugin_update",
          assetUrl,
          sha256 || "",
        )) as {
          success?: boolean;
          error?: string;
        };
        if (raw && raw.success === false) {
          throw new Error(raw.error || "Millennium update failed");
        }
        emit(
          "loader/plugin_download_info",
          90,
          "download_progress_info.installing_plugin",
        );
        return raw;
      } finally {
        emit("loader/plugin_download_finish", name);
      }
    },
  };
}

/** Dual-mode routerHook wrapper.
 *
 *  `/library` is GamepadUI's horizontal tabbed library page (Desktop Steam
 *  uses Collections instead, so patching `/library` on Desktop only adds
 *  per-render overhead and bails). `/library/app/:appid` and other routes
 *  stay dual-mode so game details pages work in both Desktop and Big Picture.
 */
export const routerHook = {
  addPatch(path: string, patch: unknown): unknown {
    const hook = getMillenniumApi().routerHook;
    if (!hook) return patch;
    let desktopToken: unknown;
    if (path !== "/library") {
      desktopToken = hook.addPatch(path, patch, UI_MODE_DESKTOP);
    }
    let gamepadToken: unknown;
    try {
      gamepadToken = hook.addPatch(path, patch, UI_MODE_GAMEPAD);
    } catch {
      gamepadToken = undefined;
    }
    return { __unifideckDualPatch: true, desktopToken, gamepadToken };
  },
  removePatch(path: string, token: unknown): void {
    const hook = getMillenniumApi().routerHook;
    if (!hook || !token) return;
    const dual = token as {
      __unifideckDualPatch?: boolean;
      desktopToken?: unknown;
      gamepadToken?: unknown;
    };
    if (dual.__unifideckDualPatch) {
      if (dual.desktopToken !== undefined) {
        try {
          hook.removePatch(path, dual.desktopToken, UI_MODE_DESKTOP);
        } catch {
          // ignore cleanup failures
        }
      }
      if (dual.gamepadToken !== undefined) {
        try {
          hook.removePatch(path, dual.gamepadToken, UI_MODE_GAMEPAD);
        } catch {
          // ignore cleanup failures
        }
      }
      return;
    }
    hook.removePatch(path, token, UI_MODE_DESKTOP);
  },
  addRoute(path: string, component: unknown, props?: unknown): void {
    getMillenniumApi().routerHook?.addRoute?.(path, component, props);
  },
  removeRoute(path: string): void {
    getMillenniumApi().routerHook?.removeRoute?.(path);
  },
};

export const toaster = {
  toast(data: Record<string, unknown>): unknown {
    const t = getMillenniumApi().toaster;
    if (t?.toast) {
      return t.toast(data);
    }
    console.info("[Unifideck Toast]", data.title, data.body);
    return undefined;
  },
};

export enum FileSelectionType {
  FILE = 0,
  FOLDER = 1,
}

export interface FilePickerRes {
  path: string;
  realpath: string;
}

interface FsEntry {
  name: string;
  path: string;
  realpath: string;
  is_dir: boolean;
}

interface FsListResponse {
  path: string;
  parent: string | null;
  entries: FsEntry[];
  error?: string;
}

interface PickerModalProps {
  selectionType: FileSelectionType;
  startPath: string;
  includeFiles: boolean;
  includeFolders: boolean;
  extensions?: string[];
  showHidden: boolean;
  allowAllFiles: boolean;
  onSelect: (res: FilePickerRes) => void;
  onCancel: () => void;
  closeModal?: () => void;
}

const MillenniumFilePickerModal: React.FC<PickerModalProps> = ({
  selectionType,
  startPath,
  includeFiles,
  includeFolders,
  extensions,
  showHidden,
  allowAllFiles,
  onSelect,
  onCancel,
  closeModal,
}) => {
  const api = getMillenniumApi();
  const ConfirmModal = api.ConfirmModal;

  const [currentPath, setCurrentPath] = useState(startPath);
  const [parentPath, setParentPath] = useState<string | null>(null);
  const [entries, setEntries] = useState<FsEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [filterExts, setFilterExts] = useState(
    Boolean(extensions && extensions.length > 0),
  );

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    void postDaemon("/fs/list", "fs_list", {
      path: currentPath,
      include_files: includeFiles,
      include_folders: includeFolders,
      extensions: filterExts ? extensions : [],
      show_hidden: showHidden,
    })
      .then((res) => {
        if (!alive) return;
        const data = res as FsListResponse;
        setCurrentPath(data.path || currentPath);
        setParentPath(data.parent ?? null);
        setEntries(Array.isArray(data.entries) ? data.entries : []);
        setError(data.error ?? null);
      })
      .catch((err) => {
        if (!alive) return;
        setError(String(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [
    currentPath,
    includeFiles,
    includeFolders,
    filterExts,
    showHidden,
    extensions,
  ]);

  if (!ConfirmModal) {
    return null;
  }

  const handleClose = () => {
    onCancel();
    closeModal?.();
  };

  const handleConfirmFolder = () => {
    onSelect({ path: currentPath, realpath: currentPath });
    closeModal?.();
  };

  return (
    <ConfirmModal
      strTitle={
        selectionType === FileSelectionType.FOLDER
          ? "Select Folder"
          : "Select File"
      }
      bAlertDialog={selectionType !== FileSelectionType.FOLDER}
      strOKButtonText={
        selectionType === FileSelectionType.FOLDER
          ? "Select This Folder"
          : "Close"
      }
      onOK={
        selectionType === FileSelectionType.FOLDER
          ? handleConfirmFolder
          : handleClose
      }
      onCancel={handleClose}
    >
      <div
        style={{
          fontSize: "0.85em",
          opacity: 0.8,
          marginBottom: 8,
          wordBreak: "break-all",
        }}
      >
        {currentPath}
      </div>

      <Focusable style={{ display: "flex", gap: 6, marginBottom: 8 }}>
        {parentPath && (
          <DialogButton
            onClick={() => setCurrentPath(parentPath)}
            style={{ padding: "6px 10px" }}
          >
            .. (Up)
          </DialogButton>
        )}
        {allowAllFiles && extensions && extensions.length > 0 && (
          <DialogButton
            onClick={() => setFilterExts((v) => !v)}
            style={{ padding: "6px 10px" }}
          >
            {filterExts
              ? `Showing *.${extensions.join(", *.")}`
              : "Showing All Files"}
          </DialogButton>
        )}
      </Focusable>

      {loading && <div>Loading…</div>}
      {error && <div style={{ color: "#ff6b6b" }}>{error}</div>}

      <Focusable
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 4,
          maxHeight: 320,
          overflowY: "auto",
        }}
      >
        {entries.map((entry) => (
          <DialogButton
            key={entry.path}
            onClick={() => {
              if (entry.is_dir) {
                setCurrentPath(entry.path);
              } else if (selectionType === FileSelectionType.FILE) {
                onSelect({ path: entry.path, realpath: entry.realpath });
                closeModal?.();
              }
            }}
            style={{ padding: "6px 10px", textAlign: "start" }}
          >
            {entry.is_dir ? `[Dir] ${entry.name}` : entry.name}
          </DialogButton>
        ))}
        {!loading && entries.length === 0 && (
          <div style={{ opacity: 0.7, padding: 8 }}>No matching entries.</div>
        )}
      </Focusable>
    </ConfirmModal>
  );
};

export function openFilePicker(
  selectionType: FileSelectionType,
  startPath: string,
  includeFiles = true,
  includeFolders = true,
  _filter?: unknown,
  extensions?: string[],
  showHidden = false,
  allowAllFiles = true,
): Promise<FilePickerRes> {
  if (!getMillenniumApi().showModal) {
    return Promise.reject(new Error("Modal API unavailable"));
  }
  return new Promise<FilePickerRes>((resolve, reject) => {
    let settled = false;
    const handle = safeShowModal(
      <MillenniumFilePickerModal
        selectionType={selectionType}
        startPath={startPath}
        includeFiles={includeFiles}
        includeFolders={includeFolders}
        extensions={extensions}
        showHidden={showHidden}
        allowAllFiles={allowAllFiles}
        onSelect={(res) => {
          if (settled) return;
          settled = true;
          handle?.Close?.();
          resolve(res);
        }}
        onCancel={() => {
          if (settled) return;
          settled = true;
          handle?.Close?.();
          reject(new Error("File picker cancelled"));
        }}
      />,
    ) as { Close?: () => void } | undefined;
  });
}
