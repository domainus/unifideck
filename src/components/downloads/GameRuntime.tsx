import { useEffect, useState } from "react";
import { call } from "@decky/api";
import { ConfirmModal, DialogButton, Dropdown, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";
import { rpcRoutes } from "../../api/rpc-routes";
import { useRPC } from "../../api/useRPC";
import type { Game } from "../../types/api";
import type { DownloadSnapshot } from "../../stores/download-store";
import { PanelSectionRow } from "../shared/QamSection";

const WINETRICKS =
  "https://github.com/Winetricks/winetricks/blob/master/src/winetricks";
const LICENSE = "https://www.rpgmakerweb.com/run-time-package";
const platforms = ["all", "mac", "linux", "proton", "wine", "unknown"] as const;
type Platform = (typeof platforms)[number];

const labels = {
  all: "gameRuntime.all",
  mac: "gameRuntime.mac",
  linux: "gameRuntime.linux",
  wine: "gameRuntime.wine",
  proton: "gameRuntime.proton",
  unknown: "gameRuntime.unknown",
  checking: "gameRuntime.checking",
  installing: "gameRuntime.installing",
  failed: "gameRuntime.failed",
  ready: "gameRuntime.ready",
  busy: "gameRuntime.busy",
  none: "gameRuntime.none",
  missing: "gameRuntime.missing",
  unsupported: "gameRuntime.unsupported",
} as const;

type RuntimeGame = Pick<
  Game,
  "title" | "exe_path" | "executable" | "app_id" | "steam_app_id"
>;

export function launchPlatform(
  game: RuntimeGame,
  host = navigator.platform,
): Platform {
  const path = game.exe_path || game.executable || "";
  if (/\.app(?:\/Contents\/MacOS\/[^/]+)?$/i.test(path)) return "mac";
  if (/\.(exe|cmd|bat)$/i.test(path))
    return /Mac/i.test(host) ? "wine" : "proton";
  if (/\.(sh|appimage|x86_64|x86)$/i.test(path)) return "linux";
  return "unknown";
}

export function matchesPlatform(game: Game, value: string) {
  return value === "all" || launchPlatform(game) === value;
}

export function PlatformFilter({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <PanelSectionRow>
      <Dropdown
        selectedOption={value}
        rgOptions={platforms.map((data) => ({ data, label: t(labels[data]) }))}
        onChange={(option) => onChange(String(option.data))}
      />
    </PanelSectionRow>
  );
}

type LicenseProps = {
  edition: string;
  title: string;
  decide: (yes: boolean) => void;
  closeModal?: () => void;
};
function License({ edition, title, decide, closeModal }: LicenseProps) {
  const { t } = useTranslation();
  const packages = edition.startsWith("Winetricks: ");
  const url = packages ? WINETRICKS : LICENSE;
  const finish = (yes: boolean) => {
    closeModal?.();
    decide(yes);
  };
  return (
    <ConfirmModal
      strTitle={title}
      strDescription={t(
        packages ? "gameRuntime.packagesLicense" : "gameRuntime.license",
        { edition },
      )}
      strOKButtonText={t("gameRuntime.accept")}
      strCancelButtonText={t("common.cancel")}
      onOK={() => finish(true)}
      onCancel={() => finish(false)}
    >
      <DialogButton
        onClick={() => {
          const steam = (
            window as unknown as {
              SteamClient?: {
                URL?: { ExecuteSteamURL?: (url: string) => void };
              };
            }
          ).SteamClient;
          if (steam?.URL?.ExecuteSteamURL) steam.URL.ExecuteSteamURL(url);
          else window.open(url, "_blank", "noopener");
        }}
      >
        {t(packages ? "gameRuntime.packagesReview" : "gameRuntime.review")}
      </DialogButton>
    </ConfirmModal>
  );
}

export function watchRuntimeLicenses(store: {
  getSnapshot(): DownloadSnapshot;
  subscribe(fn: () => void): () => void;
}) {
  let shown = "";
  let dialog: { Close?: () => void } | undefined;
  const check = () => {
    const item = store
      .getSnapshot()
      .queue?.active?.find(
        (row) =>
          row.download_phase === "preparing" &&
          row.phase_message?.startsWith("rtp-license:"),
      );
    if (!item) {
      shown = "";
      dialog?.Close?.();
      dialog = undefined;
      return;
    }
    const edition = item.phase_message!.slice("rtp-license:".length);
    const id = [item.store, item.game_id, edition].join(":");
    if (shown === id) return;
    shown = id;
    dialog?.Close?.();
    dialog = showModal(
      <License
        title={item.game_title}
        edition={edition}
        decide={(yes) => {
          if (shown !== id) return;
          dialog = undefined;
          void call(
            rpcRoutes.respondRuntimeLicense,
            item.store,
            item.game_id,
            edition,
            yes,
          ).catch((e) => console.warn("[RTP] consent failed", e));
        }}
      />,
    ) as typeof dialog;
  };
  check();
  const unsubscribe = store.subscribe(check);
  return () => {
    unsubscribe();
    shown = "";
    dialog?.Close?.();
  };
}

interface RuntimeResult {
  status: Exclude<keyof typeof labels, Platform> | "license";
  edition?: string;
  packages?: string;
}
function options(result?: RuntimeResult) {
  if (result?.status !== "license" || !result.edition) return [];
  const choices =
    result.edition === "2000/2003" ? ["2000", "2003"] : [result.edition];
  if (result.packages) choices.push(result.packages);
  return choices;
}
function statusKey(result: RuntimeResult) {
  if (result.edition?.startsWith("Winetricks: ")) {
    if (result.status === "installing") return "gameRuntime.packagesInstalling";
    if (result.status === "ready") return "gameRuntime.packagesReady";
  }
  return result.status === "license"
    ? "gameRuntime.checking"
    : labels[result.status];
}
export function GameRuntime({
  game,
  autoCheck = false,
}: {
  game: RuntimeGame;
  autoCheck?: boolean;
}) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<RuntimeResult>();
  const repair = useRPC<[number, string], RuntimeResult>(
    rpcRoutes.repairDependencies,
  );
  const platform = launchPlatform(game);
  const appId = game.app_id ?? game.steam_app_id;
  useEffect(() => {
    if (!autoCheck || !appId) return undefined;
    let active = true;
    setStatus({ status: "checking" });
    void repair(appId, "").then(
      (result) => {
        if (active) setStatus(result);
      },
      () => {
        if (active) setStatus({ status: "failed" });
      },
    );
    return () => {
      active = false;
    };
  }, [autoCheck, appId, repair]);
  const run = async (edition = "") => {
    if (!appId) return;
    setStatus({ status: edition ? "installing" : "checking", edition });
    try {
      const result = await repair(appId, edition);
      setStatus(result);
      const choices = options(result);
      if (choices.length === 1) ask(choices[0]);
    } catch {
      setStatus({ status: "failed" });
    }
  };
  const ask = (edition: string) =>
    showModal(
      <License
        title={game.title}
        edition={edition}
        decide={(yes) => {
          if (yes) void run(edition);
          else setStatus(undefined);
        }}
      />,
    );
  const busy = status?.status === "checking" || status?.status === "installing";
  return (
    <div style={{ fontSize: 12, overflowWrap: "anywhere" }}>
      {t(labels[platform])}
      {appId != null &&
        (platform === "proton" ||
          platform === "wine" ||
          (platform === "unknown" && /Linux/.test(navigator.platform))) && (
          <DialogButton
            style={{
              fontSize: 12,
              whiteSpace: "normal",
              height: "auto",
              padding: "4px",
            }}
            disabled={busy}
            onClick={() => void run()}
          >
            {t("gameRuntime.repair")}
          </DialogButton>
        )}
      {options(status).map((v) => (
        <DialogButton
          key={v}
          onClick={() => ask(v)}
          style={{ whiteSpace: "normal", height: "auto" }}
        >
          {v.startsWith("Winetricks: ") ? v : "RPG Maker " + v}
        </DialogButton>
      ))}
      {status && status.status !== "license" && (
        <div role="status">
          {t(statusKey(status), { edition: status.edition })}
        </div>
      )}
    </div>
  );
}
