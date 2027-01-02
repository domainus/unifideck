/**
 * EmuDeckSection — QAM / Millennium settings panel for inspecting and updating
 * the headless EmuDeck backend (and optionally refreshing installed emulators).
 */
import { FC, useCallback, useEffect, useState } from "react";
import { call } from "@decky/api";
import { ButtonItem, Field } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { PanelSection, PanelSectionRow } from "../shared/QamSection";

export interface EmuDeckStatus {
  installed: boolean;
  backend_dir: string;
  emulation_dir: string;
  current_commit: string;
  last_updated: string;
  remote_commit: string;
  update_available: boolean | null;
  installed_emulators: string[];
  git_available: boolean;
  error?: string;
}

interface EmuDeckUpdateResult {
  success: boolean;
  updated?: boolean;
  previous_commit?: string;
  current_commit?: string;
  last_updated?: string;
  refreshed_emulators?: string[];
  emulator_errors?: Record<string, string>;
  status?: EmuDeckStatus;
  error?: string;
}

function formatShortDate(iso: string): string {
  if (!iso) return "";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso.slice(0, 10);
  return parsed.toISOString().slice(0, 10);
}

export const EmuDeckSection: FC = () => {
  const { t } = useTranslation();
  const [status, setStatus] = useState<EmuDeckStatus | null>(null);
  const [busyMode, setBusyMode] = useState<
    null | "check" | "backend" | "emulators"
  >(null);
  const [feedback, setFeedback] = useState<string>("");

  const fetchStatus = useCallback(
    async (checkRemote: boolean) => {
      if (checkRemote) {
        setBusyMode("check");
        setFeedback("");
      }
      try {
        const raw = await call<[boolean], unknown>(
          rpcRoutes.getEmuDeckStatus,
          checkRemote,
        );
        const data = unwrapRpcEnvelope<EmuDeckStatus>(raw, {
          route: rpcRoutes.getEmuDeckStatus,
          throwing: false,
        });
        if (data) {
          setStatus(data);
          if (checkRemote) {
            if (data.error) {
              setFeedback(data.error);
            } else if (data.update_available === true && data.remote_commit) {
              setFeedback(
                t("emudeck.updateAvailable", { commit: data.remote_commit }),
              );
            } else if (data.update_available === false) {
              setFeedback(t("emudeck.upToDate"));
            }
          }
        }
      } catch {
        if (checkRemote) {
          setFeedback(t("emudeck.checkFailed"));
        }
      } finally {
        if (checkRemote) {
          setBusyMode(null);
        }
      }
    },
    [t],
  );

  useEffect(() => {
    void fetchStatus(false);
  }, [fetchStatus]);

  const runUpdate = async (refreshEmulators: boolean) => {
    setBusyMode(refreshEmulators ? "emulators" : "backend");
    setFeedback("");
    try {
      const raw = await call<[boolean], unknown>(
        rpcRoutes.updateEmuDeckBackend,
        refreshEmulators,
      );
      const res = unwrapRpcEnvelope<EmuDeckUpdateResult>(raw, {
        route: rpcRoutes.updateEmuDeckBackend,
        throwing: false,
      });
      if (res?.status) {
        setStatus(res.status);
      }
      if (!res?.success) {
        setFeedback(res?.error || t("emudeck.updateFailed"));
        return;
      }
      const errCount = Object.keys(res.emulator_errors || {}).length;
      if (refreshEmulators) {
        const refreshedCount = (res.refreshed_emulators || []).length;
        setFeedback(
          errCount > 0
            ? t("emudeck.emulatorsPartial", {
                updated: refreshedCount,
                failed: errCount,
              })
            : t("emudeck.emulatorsUpdated", { count: refreshedCount }),
        );
      } else if (res.updated && res.current_commit) {
        setFeedback(t("emudeck.updatedTo", { commit: res.current_commit }));
      } else {
        setFeedback(t("emudeck.upToDate"));
      }
    } catch {
      setFeedback(t("emudeck.updateFailed"));
    } finally {
      setBusyMode(null);
    }
  };

  const isBusy = busyMode !== null;
  const emuCount = status?.installed_emulators.length ?? 0;
  const commitDate = formatShortDate(status?.last_updated || "");

  const statusLine = (() => {
    if (!status) return t("emudeck.loading");
    if (!status.git_available) return t("emudeck.gitMissing");
    if (!status.installed) return t("emudeck.notInstalled");
    if (status.update_available && status.remote_commit) {
      return t("emudeck.statusUpdateAvailable", {
        current: status.current_commit || "?",
        remote: status.remote_commit,
      });
    }
    const versionPart = status.current_commit
      ? commitDate
        ? `${status.current_commit} (${commitDate})`
        : status.current_commit
      : t("emudeck.unknownCommit");
    return emuCount > 0
      ? t("emudeck.statusReadyWithEmulators", {
          version: versionPart,
          count: emuCount,
        })
      : t("emudeck.statusReady", { version: versionPart });
  })();

  const primaryLabel = (() => {
    if (busyMode === "backend") return t("emudeck.updatingBackend");
    if (status && !status.installed) return t("emudeck.installBackend");
    if (status?.update_available) return t("emudeck.updateBackendAvailable");
    return t("emudeck.updateBackend");
  })();

  return (
    <PanelSection title={t("emudeck.title")}>
      <PanelSectionRow>
        <Field
          label={t("emudeck.statusLabel")}
          description={feedback ? `${statusLine} — ${feedback}` : statusLine}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          disabled={isBusy || (status !== null && !status.git_available)}
          onClick={() => void runUpdate(false)}
        >
          {primaryLabel}
        </ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          disabled={isBusy || (status !== null && !status.git_available)}
          onClick={() => void fetchStatus(true)}
        >
          {busyMode === "check"
            ? t("emudeck.checking")
            : t("emudeck.checkUpdates")}
        </ButtonItem>
      </PanelSectionRow>
      {emuCount > 0 && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={isBusy || (status !== null && !status.git_available)}
            onClick={() => void runUpdate(true)}
          >
            {busyMode === "emulators"
              ? t("emudeck.updatingEmulators")
              : t("emudeck.updateEmulators", { count: emuCount })}
          </ButtonItem>
        </PanelSectionRow>
      )}
    </PanelSection>
  );
};
