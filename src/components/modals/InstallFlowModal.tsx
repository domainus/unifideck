import { useEffect, useRef } from "react";
import i18n from "i18next";
import { DownloadProvider, useDownloads } from "../../contexts/DownloadContext";
import { resolvePlaySection } from "../../hooks/resolvePlaySection";
import { useGameInfo } from "../../hooks/useGameInfo";
import { useInstallAction } from "../../hooks/usePlayActions";
import { useXboxPcStatus } from "../../hooks/useXboxPcStatus";

interface Props {
  appId: number;
  onDone: () => void;
}

// Steam closes its menu immediately. Keep the hooks alive until the picker
// and any follow-up prompts finish, including cancellation.
function InstallFlow({ appId, onDone }: Props) {
  const info = useGameInfo(appId);
  const { queue } = useDownloads();
  const xbox = useXboxPcStatus();
  const { install } = useInstallAction(info.data);
  const started = useRef(false);
  useEffect(() => {
    if (started.current || info.status === "loading") return;
    if (info.data?.store_tags?.includes("xbox_pc") && xbox.loading) return;
    started.current = true;
    if (resolvePlaySection(appId, info, queue, xbox).kind !== "not-installed") {
      onDone();
      return;
    }
    void install()
      .catch((e) => console.error("[Unifideck] menu install failed", e))
      .finally(onDone);
  }, [appId, onDone, info, install, queue, xbox]);
  return <div>{i18n.t("storageSettings.loading")}</div>;
}

export function InstallFlowModal(props: Props) {
  return (
    <DownloadProvider>
      <InstallFlow {...props} />
    </DownloadProvider>
  );
}
