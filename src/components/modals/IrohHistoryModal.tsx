/**
 * IrohHistoryModal — browse and restore previous save snapshots for a game.
 */
import { FC, useCallback, useEffect, useState } from "react";
import { call } from "@decky/api";
import { ConfirmModal, DialogButton } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";

export interface IrohSnapshot {
  device_id: string;
  updated_at: number;
  file_count: number;
  total_bytes: number;
  archive_hash: string;
}

interface Props {
  store: string;
  gameId: string;
  title: string;
  onClose: () => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const IrohHistoryModal: FC<Props> = ({
  store,
  gameId,
  title,
  onClose,
}) => {
  const { t } = useTranslation();
  const [versions, setVersions] = useState<IrohSnapshot[]>([]);
  const [loading, setLoading] = useState(true);
  const [restoringHash, setRestoringHash] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string>("");

  const loadHistory = useCallback(async () => {
    setLoading(true);
    try {
      const raw = await call<[string, string], unknown>(
        rpcRoutes.listIrohSaveHistory,
        store,
        gameId,
      );
      const res = unwrapRpcEnvelope<{ versions?: IrohSnapshot[] }>(raw, {
        route: rpcRoutes.listIrohSaveHistory,
        throwing: false,
      });
      setVersions(res?.versions ?? []);
    } finally {
      setLoading(false);
    }
  }, [store, gameId]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  const restore = async (snap: IrohSnapshot) => {
    setRestoringHash(snap.archive_hash);
    setStatusMsg("");
    try {
      const raw = await call<[string, string, string], unknown>(
        rpcRoutes.restoreIrohSaveVersion,
        store,
        gameId,
        snap.archive_hash,
      );
      const res = unwrapRpcEnvelope<{
        extracted_files?: number;
        error?: string;
      }>(raw, { route: rpcRoutes.restoreIrohSaveVersion, throwing: false });
      if (res && !res.error) {
        setStatusMsg(t("irohSync.historyRestored"));
      } else {
        setStatusMsg(res?.error || t("irohSync.historyRestoreFailed"));
      }
    } finally {
      setRestoringHash(null);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("irohSync.historyTitle", { title })}
      strOKButtonText={t("common.ok")}
      bAlertDialog
      onOK={onClose}
      onCancel={onClose}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "8px",
          maxHeight: "340px",
          overflowY: "auto",
        }}
      >
        {statusMsg && (
          <div style={{ fontSize: 13, color: "#66c0f4" }}>{statusMsg}</div>
        )}
        {loading && (
          <div style={{ fontSize: 13 }}>{t("irohSync.historyLoading")}</div>
        )}
        {!loading && versions.length === 0 && (
          <div style={{ fontSize: 13, opacity: 0.75 }}>
            {t("irohSync.historyEmpty")}
          </div>
        )}
        {versions.map((snap) => {
          const when = new Date(snap.updated_at * 1000).toLocaleString();
          return (
            <div
              key={`${snap.archive_hash}-${snap.updated_at}`}
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "8px",
                padding: "6px 8px",
                borderRadius: "6px",
                background: "rgba(255,255,255,0.04)",
              }}
            >
              <div style={{ fontSize: 12 }}>
                <div>{when}</div>
                <div style={{ opacity: 0.75 }}>
                  {snap.device_id} · {snap.file_count} ·{" "}
                  {formatBytes(snap.total_bytes)}
                </div>
              </div>
              <DialogButton
                disabled={restoringHash !== null}
                onClick={() => void restore(snap)}
              >
                {t("irohSync.restoreSnapshot")}
              </DialogButton>
            </div>
          );
        })}
      </div>
    </ConfirmModal>
  );
};
