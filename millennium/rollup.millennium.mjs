/**
 * Rollup build for the Millennium v3 plugin bundle.
 *
 * Compiles the exact same `src/index.tsx` used by Decky Loader, swapping only
 * `@decky/api` and `@decky/ui` for the thin Millennium shims and emitting a
 * ready-to-install Millennium plugin directory under `millennium/dist/`.
 */
import commonjs from "@rollup/plugin-commonjs";
import json from "@rollup/plugin-json";
import nodeResolve from "@rollup/plugin-node-resolve";
import replace from "@rollup/plugin-replace";
import typescript from "@rollup/plugin-typescript";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const outDir = path.join(__dirname, "dist");
const shimApi = path.join(__dirname, "shims", "decky-api.tsx");
const shimUi = path.join(__dirname, "shims", "decky-ui.tsx");

const PLUGIN_NAME = "unifideck";

/** Redirect @decky/api and @decky/ui imports to Millennium shims. */
function millenniumAliasPlugin() {
  return {
    name: "unifideck-millennium-alias",
    resolveId(source) {
      if (source === "@decky/api" || source.startsWith("@decky/api/")) {
        return shimApi;
      }
      if (source === "@decky/ui" || source.startsWith("@decky/ui/")) {
        return shimUi;
      }
      return null;
    },
  };
}

/** Copy Millennium plugin.json and backend/main.lua into millennium/dist/. */
function copyMillenniumAssetsPlugin() {
  return {
    name: "unifideck-copy-millennium-assets",
    writeBundle() {
      const backendOut = path.join(outDir, "backend");
      fs.mkdirSync(backendOut, { recursive: true });
      fs.copyFileSync(
        path.join(__dirname, "plugin.json"),
        path.join(outDir, "plugin.json"),
      );
      fs.copyFileSync(
        path.join(__dirname, "backend", "main.lua"),
        path.join(backendOut, "main.lua"),
      );
    },
  };
}

const BANNER = `const MILLENNIUM_IS_CLIENT_MODULE = true;
const pluginName = ${JSON.stringify(PLUGIN_NAME)};
(function () {
  if (!window.PLUGIN_LIST) window.PLUGIN_LIST = {};
  if (!window.PLUGIN_LIST[pluginName]) window.PLUGIN_LIST[pluginName] = {};
  if (!window.MILLENNIUM_PLUGIN_SETTINGS_STORE) window.MILLENNIUM_PLUGIN_SETTINGS_STORE = {};
  if (!window.MILLENNIUM_PLUGIN_SETTINGS_STORE[pluginName]) window.MILLENNIUM_PLUGIN_SETTINGS_STORE[pluginName] = {};
  if (!window.MILLENNIUM_SIDEBAR_NAVIGATION_PANELS) window.MILLENNIUM_SIDEBAR_NAVIGATION_PANELS = {};
  if (!window.DFL && window.MILLENNIUM_API) window.DFL = window.MILLENNIUM_API;
})();
const __unifideckMillenniumBundle = (function () {
`;

const FOOTER = `
  return __unifideck_exports;
})();
(async function ExecutePluginModule() {
  try {
    const mod = __unifideckMillenniumBundle;
    Object.assign(window.PLUGIN_LIST[pluginName], {
      ...mod,
      __millennium_internal_plugin_name_do_not_use_or_change__: pluginName,
    });
    const factory = typeof mod.default === "function" ? mod.default : null;
    if (!factory) {
      console.error("[Unifideck/Millennium] Missing default plugin export");
      return;
    }
    const mounted = await factory();
    if (mounted && mounted.icon !== undefined && mounted.content !== undefined) {
      if (mounted.title === undefined) mounted.title = "Unifideck";
      window.MILLENNIUM_SIDEBAR_NAVIGATION_PANELS[pluginName] = mounted;
      window.MILLENNIUM_BACKEND_IPC?.postMessage?.(1, { pluginName });
      console.log("[Unifideck/Millennium] Mounted in Millennium sidebar");
    } else {
      console.warn("[Unifideck/Millennium] Plugin did not return sidebar props", mounted);
    }
  } catch (err) {
    console.error("[Unifideck/Millennium] Failed to initialize plugin:", err);
  }
})();
`;

export default {
  input: path.join(repoRoot, "src", "index.tsx"),
  external: [
    "react",
    "react-dom",
    "react-dom/client",
    "react/jsx-runtime",
  ],
  output: {
    file: path.join(outDir, ".millennium", "Dist", "index.js"),
    format: "iife",
    name: "__unifideck_exports",
    exports: "named",
    globals: {
      react: "window.SP_REACT",
      "react-dom": "window.SP_REACTDOM",
      "react-dom/client": "window.SP_REACTDOM",
      "react/jsx-runtime": "window.SP_JSX_FACTORY",
    },
    banner: BANNER,
    footer: FOOTER,
    sourcemap: false,
  },
  plugins: [
    millenniumAliasPlugin(),
    replace({
      preventAssignment: true,
      "process.env.NODE_ENV": JSON.stringify("production"),
    }),
    nodeResolve({
      browser: true,
      extensions: [".mjs", ".js", ".json", ".ts", ".tsx"],
    }),
    commonjs(),
    json(),
    typescript({
      tsconfig: path.join(__dirname, "tsconfig.millennium.json"),
    }),
    copyMillenniumAssetsPlugin(),
  ],
};
