import { useState } from "react";
import { ConfirmModal, DialogButton, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";
import { rpcRoutes } from "../../api/rpc-routes";
import { useRPC, useRPCQuery } from "../../api/useRPC";
import type { Game } from "../../types/api";
import { ChangeExecutableModal } from "../modals/ChangeExecutableModal";
import { GameRuntime } from "./GameRuntime";

interface Report {
  notproton?: { exit: number | null; prefix: boolean };
  failure?: { kind: string; error_code: string };
  profile?: { tool: string; fixes: string[]; timestamp: number };
  paired: boolean;
}

export function diagnosis(code: string) {
  switch (code) {
    case "GameNotFoundError":
    case "rc=2":
      return "files";
    case "ProtonUnavailableError":
    case "UmuRuntimeError":
      return "proton";
    case "DependencyMissingError":
    case "rc=3":
      return "runtime";
    case "PrefixCorruptedError":
    case "rc=7":
      return "prefix";
    case "LicenceRefusedError":
      return "license";
    default:
      return "unknown";
  }
}

export function LaunchReport({
  game,
  appId,
  closeModal,
}: {
  game: Game;
  appId: number;
  closeModal?: () => void;
}) {
  const { t } = useTranslation();
  const key = game.store + ":" + game.store_game_id;
  const { data, loading, error } = useRPCQuery<[string], Report>(
    rpcRoutes.launchReport,
    [key],
  );
  const exchange = useRPC<[string, string], Report>(rpcRoutes.launchReport);
  const [peer, setPeer] = useState<Report["profile"]>();
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const transfer = async (action: "share" | "peer") => {
    setBusy(true);
    setStatus("");
    try {
      const result = await exchange(key, action);
      if (action === "peer") setPeer(result.profile);
      setStatus(
        !result.profile
          ? t("common.unknown")
          : action === "share"
          ? t("common.ok")
          : "",
      );
    } catch {
      setStatus(t("downloads.failed"));
    } finally {
      setBusy(false);
    }
  };
  const messages = {
    files: t("errors.download.directoryNotFound"),
    proton: t("launchReport.proton"),
    prefix: t("launchReport.prefix"),
    runtime: t("launchReport.runtime"),
    license: t("launchReport.license"),
    unknown:
      data?.failure?.kind === "fast_boot"
        ? t("library.circuitBreaker.failureKind.fastBoot")
        : t("library.circuitBreaker.failureKind.launcherError"),
  };
  const issue = diagnosis(data?.failure?.error_code ?? "");
  const renderProfile = (profile: Report["profile"]) =>
    profile && (
      <div style={{ marginBlock: 10, overflowWrap: "anywhere" }}>
        <strong>{profile.tool}</strong> ·{" "}
        {new Date(profile.timestamp * 1000).toLocaleDateString()}
        <div>{profile.fixes.join(" · ")}</div>
      </div>
    );
  return (
    <ConfirmModal
      bAlertDialog
      strTitle={game.title}
      strOKButtonText={t("common.close")}
      onOK={closeModal}
      onCancel={closeModal}
    >
      {loading && t("common.loading")}
      {error && t("downloads.failed")}
      {data && (
        <>
          <div role="status">
            {data.notproton ? (
              <div>
                NotProton ·{" "}
                {data.notproton.prefix ? "Prefix ready" : "Prefix missing"}
                {data.notproton.exit != null &&
                  ` · Exit code ${data.notproton.exit}`}
              </div>
            ) : data.failure ? (
              <>
                {messages[issue]} <code>{data.failure.error_code}</code>
              </>
            ) : (
              t("launchReport.clean")
            )}
          </div>
          {issue === "files" && (
            <DialogButton
              onClick={() =>
                showModal(
                  <ChangeExecutableModal
                    appId={appId}
                    store={game.store}
                    gameId={game.store_game_id}
                    gameTitle={game.title}
                    closeModal={() => {}}
                  />,
                )
              }
            >
              {t("play.exe.menuItem")}
            </DialogButton>
          )}
          <GameRuntime
            game={{ ...game, app_id: appId }}
            autoCheck={issue === "runtime"}
          />
          {data.profile && (
            <>
              <h4>{t("launchReport.last")}</h4>
              {renderProfile(data.profile)}
            </>
          )}
          {data.paired && (
            <>
              {data.profile && (
                <DialogButton
                  disabled={busy}
                  onClick={() => void transfer("share")}
                >
                  {t("launchReport.share")}
                </DialogButton>
              )}
              <DialogButton
                disabled={busy}
                onClick={() => void transfer("peer")}
              >
                {t("launchReport.peer")}
              </DialogButton>
              {renderProfile(peer)}
              <div role="status">{busy ? t("common.working") : status}</div>
            </>
          )}
        </>
      )}
    </ConfirmModal>
  );
}
