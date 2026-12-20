/**
 * IrohSteamGameModal — per-game P2P save-sync control for a native Steam game.
 *
 * Opened from the game's gear/options menu (right above "Properties…") or from
 * the "P2P SAVES" status row under the Play bar on tracked Steam games.
 * Lets the user:
 *  1. Toggle P2P save tracking ON / OFF for this specific game.
 *  2. See live sync status + Local vs P2P Peer save snapshots.
 *  3. Inspect, override, or reset the detected save folder.
 *  4. Manually force a Pull (download) or Push (upload).
 */
import { FC, useState } from "react";
import { call } from "@decky/api";
import { ConfirmModal, DialogButton, Focusable, ToggleField } from "@decky/ui";
import { useTranslation } from "react-i18next";
import {
  FaCloud,
  FaCloudDownloadAlt,
  FaCloudUploadAlt,
  FaDesktop,
  FaExclamationTriangle,
  FaFolderOpen,
  FaSyncAlt,
  FaUndo,
} from "react-icons/fa";

import { rpcRoutes } from "../../api/rpc-routes";
import { EventBusClient, useEventBus } from "../../api/event-bus-client";
import { markCloudOpPending } from "../../api/cloud-save-pending";
import { useRPCMutation } from "../../api/useRPC";
import {
  useCloudSaveStatus,
  type SaveSnapshot,
} from "../../hooks/useCloudSaveStatus";
import { useToast } from "../../hooks/useToast";
import { headerText, toastText } from "../../services/toast-text";
import { setSteamAppTrackedLocal, useIrohStore } from "../../stores/iroh-store";
import { Events } from "../../types/events";
import { UI, withAlpha } from "../../lib/ui-colors";
import { formatBytes, formatTimestamp } from "../../utils/format";
import { StoragePathPicker } from "./StoragePathPicker";
import { CloudSaveModal } from "./CloudSaveModal";

interface SteamGameModalProps {
  appId: number;
  gameTitle: string;
  closeModal?: () => void;
}

const rowStyle = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
} as const;

const actionBtnStyle = {
  minWidth: 180,
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: 8,
} as const;

function describeStatusLabel(
  t: (k: string) => string,
  syncing: boolean,
  resolved: boolean,
  verdict: string | null | undefined,
  hasLocal: boolean,
  hasRemote: boolean,
  checkFailed: boolean,
): { text: string; color: string } {
  if (syncing) {
    return { text: t("play.cloudSave.statusSyncing"), color: UI.blue };
  }
  if (!resolved) {
    return { text: t("play.cloudSave.statusUnresolved"), color: UI.amber };
  }
  if (checkFailed) {
    return { text: t("play.cloudSave.checkConnection"), color: UI.amber };
  }
  if (verdict === "conflict") {
    return { text: t("irohSync.statusConflict"), color: UI.danger };
  }
  if (verdict === "cloud_newer") {
    return { text: t("irohSync.statusPeerNewer"), color: UI.blue };
  }
  if (verdict === "local_newer") {
    return { text: t("irohSync.statusLocalNewer"), color: UI.amber };
  }
  if (verdict === "in_sync" || (hasLocal && hasRemote)) {
    return { text: t("play.cloudSave.statusInSync"), color: UI.green };
  }
  if (hasRemote) {
    return { text: t("irohSync.statusPeerNewer"), color: UI.blue };
  }
  if (hasLocal) {
    return { text: t("irohSync.statusLocalNewer"), color: UI.amber };
  }
  return { text: t("play.cloudSave.statusNoSaves"), color: UI.subtle };
}

export const IrohSteamGameModal: FC<SteamGameModalProps> = ({
  appId,
  gameTitle,
  closeModal,
}) => {
  const { t } = useTranslation();
  const toast = useToast();
  const iroh = useIrohStore();
  const gameId = String(appId);
  const tracked = iroh.trackedSteamIds.has(appId);

  const live = useCloudSaveStatus("steam", gameId, { forceEnabled: tracked });
  const status = live.data;

  const pull = useRPCMutation<[string, string, boolean], unknown>(
    rpcRoutes.cloudSavePull,
  );
  const push = useRPCMutation<[string, string], unknown>(
    rpcRoutes.cloudSavePush,
  );
  const setPath = useRPCMutation<[string, string, string], unknown>(
    rpcRoutes.setGameSavePath,
  );

  const [toggling, setToggling] = useState(false);
  const [picking, setPicking] = useState(false);
  const [triggered, setTriggered] = useState(false);

  const clearTriggered = (p: Record<string, unknown>) => {
    if (p.store === "steam" && p.game_id === gameId) setTriggered(false);
  };
  useEventBus(Events.CLOUD_SYNC_DOWN_COMPLETE, clearTriggered, [gameId]);
  useEventBus(Events.CLOUD_SYNC_DOWN_FAILED, clearTriggered, [gameId]);
  useEventBus(Events.CLOUD_SYNC_UP_COMPLETE, clearTriggered, [gameId]);
  useEventBus(Events.CLOUD_SYNC_UP_FAILED, clearTriggered, [gameId]);

  const onToggleTracked = async (next: boolean) => {
    setToggling(true);
    try {
      await call<[string, boolean, string, string], unknown>(
        rpcRoutes.setIrohSteamGameTracked,
        gameId,
        next,
        gameTitle,
        status?.save_path ?? "",
      );
      setSteamAppTrackedLocal(appId, next);
      if (next) {
        void live.refetch();
      }
    } finally {
      setToggling(false);
    }
  };

  const onDownload = async () => {
    markCloudOpPending("steam", gameId, "down");
    setTriggered(true);
    toast.info(
      headerText("toasts.header.cloudSaves"),
      toastText("toasts.cloudPullStarted"),
    );
    await pull.mutate("steam", gameId, true);
    EventBusClient.bumpToFast();
    void live.refetch();
  };

  const onUpload = async () => {
    markCloudOpPending("steam", gameId, "up");
    setTriggered(true);
    toast.info(
      headerText("toasts.header.cloudSaves"),
      toastText("toasts.cloudPushStarted"),
    );
    await push.mutate("steam", gameId);
    EventBusClient.bumpToFast();
    void live.refetch();
  };

  const onPickFolder = async (chosen: string) => {
    setPicking(false);
    const r = await setPath.mutate("steam", gameId, chosen);
    if (r !== null) {
      await call<[string, boolean, string, string], unknown>(
        rpcRoutes.setIrohSteamGameTracked,
        gameId,
        true,
        gameTitle,
        chosen,
      );
      setSteamAppTrackedLocal(appId, true);
      toast.success(
        headerText("toasts.header.cloudSaves"),
        toastText("toasts.cloudSavePathSet"),
      );
      void live.refetch();
    } else {
      toast.error(
        headerText("toasts.header.cloudSaves"),
        toastText("toasts.cloudSavePathFailed"),
      );
    }
  };

  const onResetPath = async () => {
    const r = await setPath.mutate("steam", gameId, "");
    if (r !== null) {
      toast.success(
        headerText("toasts.header.cloudSaves"),
        toastText("toasts.cloudSavePathReset"),
      );
      void live.refetch();
    } else {
      toast.error(
        headerText("toasts.header.cloudSaves"),
        toastText("toasts.cloudSavePathFailed"),
      );
    }
  };

  const describeSnap = (snap: Partial<SaveSnapshot>): string => {
    const parts: string[] = [];
    if (snap.file_count) {
      parts.push(t("play.cloudSave.filesCount", { count: snap.file_count }));
    }
    if (snap.total_bytes) parts.push(formatBytes(snap.total_bytes));
    if (snap.timestamp) parts.push(formatTimestamp(snap.timestamp));
    return parts.length
      ? parts.join(" · ")
      : t("play.cloudSave.unknownDetails");
  };

  if (picking) {
    return (
      <ConfirmModal
        strTitle={t("play.cloudSave.setLocationTitle")}
        strDescription={t("play.cloudSave.setLocationHint")}
        bAlertDialog
        strOKButtonText={t("common.cancel")}
        onOK={() => setPicking(false)}
        onCancel={() => setPicking(false)}
      >
        <StoragePathPicker
          startPath={status?.browse_start || "/home/deck"}
          onConfirm={(p) => void onPickFolder(p)}
        />
      </ConfirmModal>
    );
  }

  const syncing = triggered || Boolean(status?.in_progress);
  const busy = syncing || pull.loading || push.loading || toggling;
  const local: Partial<SaveSnapshot> = status?.local_snapshot ?? {};
  const remote = status?.remote_snapshot ?? null;
  const badge = status
    ? describeStatusLabel(
        t,
        syncing,
        status.save_path_resolved,
        status.sync_verdict,
        status.has_local_saves,
        Boolean(remote || status.has_cloud_saves),
        status.cloud_check_failed,
      )
    : null;

  const canDownload = Boolean(!busy && tracked && status?.save_path_resolved);
  const canUpload = Boolean(
    !busy && tracked && status?.save_path_resolved && status?.has_local_saves,
  );

  return (
    <ConfirmModal
      strTitle={t("irohSync.gameModalTitle", { game: gameTitle })}
      strDescription=""
      bAlertDialog
      strOKButtonText={t("play.cloudSave.close")}
      onOK={closeModal}
      onCancel={closeModal}
    >
      <div style={{ padding: "8px 0" }}>
        <ToggleField
          label={t("irohSync.trackThisGame")}
          description={t("irohSync.trackThisGameDesc")}
          checked={tracked}
          disabled={toggling}
          onChange={(checked) => void onToggleTracked(checked)}
        />

        {tracked && !status && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              padding: "12px 0",
              color: UI.subtle,
              fontSize: 13,
            }}
          >
            <FaSyncAlt className="unifideck-cloud-spin" />
            <span>{t("irohSync.statusChecking")}</span>
          </div>
        )}

        {tracked && status && (
          <div style={{ marginTop: 10 }}>
            {badge && (
              <div
                style={{
                  ...rowStyle,
                  marginBottom: 12,
                  padding: "8px 12px",
                  borderRadius: 8,
                  background: withAlpha(badge.color, 0.12),
                  fontSize: 13,
                }}
              >
                <span style={{ color: UI.subtle }}>
                  {t("irohSync.syncStatusLabel")}
                </span>
                <span style={{ color: badge.color, fontWeight: 600 }}>
                  {badge.text}
                </span>
              </div>
            )}

            {!status.save_path_resolved && (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                  marginBottom: 12,
                  padding: 10,
                  borderRadius: 8,
                  background: withAlpha(UI.amber, 0.08),
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    color: UI.amber,
                    fontSize: 13,
                  }}
                >
                  <FaExclamationTriangle size={16} />
                  <span>{t("play.cloudSave.statusUnresolved")}</span>
                </div>
                <span style={{ fontSize: 12, color: UI.subtle }}>
                  {t("play.cloudSave.unresolvedHint")}
                </span>
                <DialogButton
                  onClick={() => setPicking(true)}
                  style={{
                    ...actionBtnStyle,
                    minWidth: 0,
                    alignSelf: "flex-start",
                  }}
                >
                  <FaFolderOpen /> {t("play.cloudSave.setLocation")}
                </DialogButton>
              </div>
            )}

            {status.save_path_resolved && (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                  marginBottom: 12,
                  padding: 10,
                  borderRadius: 8,
                  background: UI.fillFaint,
                }}
              >
                <span style={{ fontSize: 12, color: UI.subtle }}>
                  {t("play.cloudSave.currentLocation")}
                </span>
                <span
                  style={{
                    fontSize: 12,
                    color: UI.text,
                    wordBreak: "break-all",
                    lineHeight: "1.4",
                  }}
                >
                  {status.save_path}
                </span>
                <Focusable
                  flow-children="row"
                  style={{ display: "flex", gap: 8, flexWrap: "wrap" }}
                >
                  <DialogButton
                    onClick={() => setPicking(true)}
                    style={{ ...actionBtnStyle, minWidth: 0 }}
                  >
                    <FaFolderOpen /> {t("play.cloudSave.changeLocation")}
                  </DialogButton>
                  {status.save_path_is_override && (
                    <DialogButton
                      disabled={setPath.loading}
                      onClick={() => void onResetPath()}
                      style={{ ...actionBtnStyle, minWidth: 0 }}
                    >
                      <FaUndo /> {t("play.cloudSave.resetLocation")}
                    </DialogButton>
                  )}
                </Focusable>
              </div>
            )}

            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: 10,
                marginBottom: 14,
                backgroundColor: UI.fillFaint,
                padding: 12,
                borderRadius: 8,
              }}
            >
              <div style={rowStyle}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <FaDesktop size={15} /> <span>{t("cloudSave.local")}</span>
                </div>
                <span style={{ fontSize: 12, color: UI.subtle }}>
                  {status.has_local_saves
                    ? describeSnap(local)
                    : t("play.cloudSave.statusNoSaves")}
                </span>
              </div>
              <div style={rowStyle}>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <FaCloud size={15} />{" "}
                  <span>
                    {remote?.device_id
                      ? `${t("irohSync.peerCopy")} · ${remote.device_id}`
                      : t("irohSync.peerCopy")}
                  </span>
                </div>
                <span style={{ fontSize: 12, color: UI.subtle }}>
                  {remote
                    ? describeSnap(remote)
                    : status.cloud_check_failed
                    ? t("play.cloudSave.checkConnection")
                    : t("play.cloudSave.noCloudData")}
                </span>
              </div>
            </div>

            <Focusable
              flow-children="row"
              style={{
                display: "flex",
                gap: 10,
                justifyContent: "center",
                marginBottom: 6,
              }}
            >
              <DialogButton
                disabled={!canDownload}
                onClick={() => void onDownload()}
                style={actionBtnStyle}
              >
                <FaCloudDownloadAlt /> {t("play.cloudSave.download")}
              </DialogButton>
              <DialogButton
                disabled={!canUpload}
                onClick={() => void onUpload()}
                style={actionBtnStyle}
              >
                <FaCloudUploadAlt /> {t("play.cloudSave.upload")}
              </DialogButton>
            </Focusable>
          </div>
        )}
      </div>
    </ConfirmModal>
  );
};

interface CloudSaveHostProps {
  store: string;
  gameId: string;
  gameTitle: string;
  closeModal?: () => void;
}

/** Loader wrapper so the game context menu can open CloudSaveModal directly. */
export const CloudSaveMenuModal: FC<CloudSaveHostProps> = ({
  store,
  gameId,
  gameTitle,
  closeModal,
}) => {
  const { t } = useTranslation();
  const { data } = useCloudSaveStatus(store, gameId);
  const close = closeModal ?? (() => {});
  if (!data) {
    return (
      <ConfirmModal
        strTitle={t("play.cloudSave.menuTitle", { game: gameTitle })}
        strDescription=""
        bAlertDialog
        strOKButtonText={t("play.cloudSave.close")}
        onOK={close}
        onCancel={close}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            padding: "12px 0",
            color: UI.subtle,
            fontSize: 13,
          }}
        >
          <FaSyncAlt className="unifideck-cloud-spin" />
          <span>{t("irohSync.statusChecking")}</span>
        </div>
      </ConfirmModal>
    );
  }
  return (
    <CloudSaveModal
      store={store}
      gameId={gameId}
      gameTitle={gameTitle}
      initialStatus={data}
      closeModal={close}
    />
  );
};
