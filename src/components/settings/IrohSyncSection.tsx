/**
 * IrohSyncSection — QAM settings panel for peer-to-peer save syncing via iroh,
 * including gamepad-friendly LAN/PIN + QR pairing and opt-in native Steam games.
 */
import { FC, useCallback, useEffect, useState } from "react";
import { call } from "@decky/api";
import { ButtonItem, Field, ToggleField, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { storeInfoStore } from "../../stores/store-info-store";
import { refreshIrohStore, setIrohActiveLocal } from "../../stores/iroh-store";
import {
  IrohPairModal,
  type IrohPinSession,
  type IrohWebPairSession,
} from "../modals/IrohPairModal";
import { IrohSteamGamesModal } from "../modals/IrohSteamGamesModal";
import { IrohTicketModal } from "../modals/IrohTicketModal";
import { PanelSection, PanelSectionRow } from "../shared/QamSection";
import { formatBytes, formatTimestamp } from "../../utils/format";

export interface IrohMetricsSummary {
  total_save_bytes: number;
  total_archive_bytes: number;
  total_history_snapshots: number;
  last_sync_ts: number;
  devices: string[];
}

export interface IrohSyncStatus {
  available: boolean;
  enabled: boolean;
  scope: "all" | "fallback";
  running: boolean;
  paired: boolean;
  doc_id: string;
  ticket: string;
  node_id: string;
  peers_connected: number;
  peer_ids: string[];
  saved_games_count: number;
  metrics?: IrohMetricsSummary | null;
}

interface IrohActionResult {
  success: boolean;
  error?: string;
  ticket?: string;
  status?: IrohSyncStatus;
  session?: IrohPinSession;
  web?: IrohWebPairSession;
}

export const IrohSyncSection: FC = () => {
  const { t } = useTranslation();
  const [status, setStatus] = useState<IrohSyncStatus | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchStatus = useCallback(async () => {
    try {
      const raw = await call<[], unknown>(rpcRoutes.getIrohSyncStatus);
      const data = unwrapRpcEnvelope<IrohSyncStatus>(raw, {
        route: rpcRoutes.getIrohSyncStatus,
        throwing: false,
      });
      if (data) setStatus(data);
    } catch {
      // Best-effort QAM panel; keep previous status if backend busy.
    }
  }, []);

  useEffect(() => {
    void fetchStatus();
  }, [fetchStatus]);

  useEffect(() => {
    if (status) {
      setIrohActiveLocal(status.enabled, status.paired);
    }
  }, [status]);

  if (!status || !status.available) return null;

  const updateConfig = async (
    enabled: boolean | null,
    scope: "all" | "fallback" | null,
  ) => {
    const previous = status;
    // Optimistically reflect the toggle change immediately while the daemon
    // starts/stops or writes settings; reconcile or roll back on completion.
    setStatus((cur) =>
      cur
        ? {
            ...cur,
            enabled: enabled ?? cur.enabled,
            scope: scope ?? cur.scope,
          }
        : cur,
    );
    setBusy(true);
    try {
      const raw = await call<[boolean | null, string | null], unknown>(
        rpcRoutes.setIrohSyncConfig,
        enabled,
        scope,
      );
      const data = unwrapRpcEnvelope<IrohSyncStatus>(raw, {
        route: rpcRoutes.setIrohSyncConfig,
        throwing: false,
      });
      if (data) setStatus(data);
      else setStatus(previous);
      void storeInfoStore.refetch();
    } catch {
      setStatus(previous);
    } finally {
      setBusy(false);
    }
  };

  const handleJoinByPin = () => {
    const handle = showModal(
      <IrohPairModal
        mode="join-pin"
        onCancel={() => handle?.Close()}
        onPaired={() => {
          handle?.Close();
          void fetchStatus();
          void refreshIrohStore();
          void storeInfoStore.refetch();
        }}
      />,
    );
  };

  const handleOpenWebQr = async () => {
    setBusy(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.openIrohWebPairing);
      const res = unwrapRpcEnvelope<IrohActionResult>(raw, {
        route: rpcRoutes.openIrohWebPairing,
        throwing: false,
      });
      if (res?.success && res.web) {
        const handle = showModal(
          <IrohPairModal
            mode="qr-web"
            web={res.web}
            onCancel={() => handle?.Close()}
            onPaired={() => {
              handle?.Close();
              void fetchStatus();
              void storeInfoStore.refetch();
            }}
          />,
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const handleOpenPinHost = async () => {
    setBusy(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.openIrohPinPairing);
      const res = unwrapRpcEnvelope<IrohActionResult>(raw, {
        route: rpcRoutes.openIrohPinPairing,
        throwing: false,
      });
      if (res?.success && res.session) {
        const handle = showModal(
          <IrohPairModal
            mode="show-pin"
            session={res.session}
            onCancel={() => handle?.Close()}
          />,
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const handleCreatePairing = async () => {
    setBusy(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.createIrohPairing);
      const res = unwrapRpcEnvelope<IrohActionResult>(raw, {
        route: rpcRoutes.createIrohPairing,
        throwing: false,
      });
      if (res?.status) setStatus(res.status);
      void storeInfoStore.refetch();
      const ticket = res?.ticket || res?.status?.ticket;
      if (res?.success && ticket) {
        const handle = showModal(
          <IrohTicketModal
            mode="show"
            ticket={ticket}
            onCancel={() => handle?.Close()}
          />,
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const handleJoinTicket = () => {
    const handle = showModal(
      <IrohTicketModal
        mode="join"
        onCancel={() => handle?.Close()}
        onSubmit={async (ticket) => {
          const raw = await call<[string], unknown>(
            rpcRoutes.joinIrohPairing,
            ticket,
          );
          const res = unwrapRpcEnvelope<IrohActionResult>(raw, {
            route: rpcRoutes.joinIrohPairing,
            throwing: false,
          });
          if (!res?.success) {
            throw new Error(res?.error || t("irohSync.errorJoinFailed"));
          }
          if (res.status) setStatus(res.status);
          void storeInfoStore.refetch();
          handle?.Close();
        }}
      />,
    );
  };

  const handleShowTicket = () => {
    if (!status.ticket) return;
    const handle = showModal(
      <IrohTicketModal
        mode="show"
        ticket={status.ticket}
        onCancel={() => handle?.Close()}
      />,
    );
  };

  const handleOpenSteamGames = () => {
    const handle = showModal(
      <IrohSteamGamesModal onClose={() => handle?.Close()} />,
    );
  };

  const handleLeave = async () => {
    setBusy(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.leaveIrohPairing);
      const res = unwrapRpcEnvelope<IrohActionResult>(raw, {
        route: rpcRoutes.leaveIrohPairing,
        throwing: false,
      });
      if (res?.status) setStatus(res.status);
      void storeInfoStore.refetch();
    } finally {
      setBusy(false);
    }
  };

  const statusLine = status.paired
    ? t("irohSync.pairedStatus", {
        peers: status.peers_connected,
        games: status.saved_games_count,
      })
    : t("irohSync.notPaired");

  return (
    <PanelSection title={t("irohSync.sectionTitle")}>
      <PanelSectionRow>
        <ToggleField
          label={t("irohSync.enableLabel")}
          description={status.enabled ? statusLine : t("irohSync.enableDesc")}
          checked={status.enabled}
          disabled={busy}
          onChange={(on: boolean) => void updateConfig(on, null)}
        />
      </PanelSectionRow>
      {status.enabled && (
        <>
          <PanelSectionRow>
            <ToggleField
              label={t("irohSync.allStoresLabel")}
              description={t("irohSync.allStoresDesc")}
              checked={status.scope === "all"}
              disabled={busy}
              onChange={(all: boolean) =>
                void updateConfig(null, all ? "all" : "fallback")
              }
            />
          </PanelSectionRow>
          {status.node_id && (
            <PanelSectionRow>
              <Field
                label={t("irohSync.nodeIdLabel")}
                description={status.node_id.slice(0, 16)}
                bottomSeparator="none"
              />
            </PanelSectionRow>
          )}
          {status.paired && status.metrics && (
            <PanelSectionRow>
              <Field
                label={t("irohSync.metricsLabel")}
                description={[
                  t("irohSync.metricsSummary", {
                    size: formatBytes(
                      status.metrics.total_archive_bytes ||
                        status.metrics.total_save_bytes,
                    ),
                    snapshots: status.metrics.total_history_snapshots,
                  }),
                  status.metrics.devices.length > 0
                    ? status.metrics.devices.join(", ")
                    : null,
                  status.metrics.last_sync_ts > 0
                    ? formatTimestamp(status.metrics.last_sync_ts)
                    : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                bottomSeparator="none"
              />
            </PanelSectionRow>
          )}
          {!status.paired ? (
            <>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={handleJoinByPin}
                >
                  {t("irohSync.pairByPin")}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={() => void handleOpenWebQr()}
                >
                  {t("irohSync.pairByQr")}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={() => void handleCreatePairing()}
                >
                  {t("irohSync.createGroup")}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={handleJoinTicket}
                >
                  {t("irohSync.joinGroup")}
                </ButtonItem>
              </PanelSectionRow>
            </>
          ) : (
            <>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={handleOpenSteamGames}
                >
                  {t("irohSync.manageSteamGames")}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={() => void handleOpenPinHost()}
                >
                  {t("irohSync.addDevicePin")}
                </ButtonItem>
              </PanelSectionRow>
              {status.ticket && (
                <PanelSectionRow>
                  <ButtonItem
                    layout="below"
                    disabled={busy}
                    onClick={handleShowTicket}
                  >
                    {t("irohSync.showTicket")}
                  </ButtonItem>
                </PanelSectionRow>
              )}
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={busy}
                  onClick={() => void handleLeave()}
                >
                  {t("irohSync.leaveGroup")}
                </ButtonItem>
              </PanelSectionRow>
            </>
          )}
        </>
      )}
    </PanelSection>
  );
};
