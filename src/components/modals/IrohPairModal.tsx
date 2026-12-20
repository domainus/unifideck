/**
 * IrohPairModal — gamepad-friendly QAM pairing modals:
 * - "join-pin": LAN discovery list + manual host/port + 6-digit PIN entry
 * - "show-pin": displays a temporary 3-minute 6-digit PIN + IP/port
 * - "qr-web": displays a scannable QR code + LAN URL and auto-closes once paired
 */
import { FC, useCallback, useEffect, useState } from "react";
import { call } from "@decky/api";
import { ConfirmModal, DialogButton, TextField } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { UI } from "../../lib/ui-colors";

export interface DiscoveredIrohPeer {
  name: string;
  host: string;
  pair_port: number;
  mode: string;
  node_id: string;
  pin_active: boolean;
}

export interface IrohPinSession {
  pin: string;
  port: number;
  hosts: string[];
  expires_in_s: number;
}

export interface IrohWebPairSession {
  url: string;
  qr_svg: string;
  expires_in_s: number;
}

interface JoinPinProps {
  mode: "join-pin";
  onPaired: () => void;
  onCancel: () => void;
}

interface ShowPinProps {
  mode: "show-pin";
  session: IrohPinSession;
  onCancel: () => void;
}

interface QrWebProps {
  mode: "qr-web";
  web: IrohWebPairSession;
  onPaired: () => void;
  onCancel: () => void;
}

type Props = JoinPinProps | ShowPinProps | QrWebProps;

const JoinByPinView: FC<JoinPinProps> = ({ onPaired, onCancel }) => {
  const { t } = useTranslation();
  const [peers, setPeers] = useState<DiscoveredIrohPeer[]>([]);
  const [scanning, setScanning] = useState(false);
  const [host, setHost] = useState("");
  const [port, setPort] = useState("9877");
  const [pin, setPin] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const scan = useCallback(async () => {
    setScanning(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.discoverIrohPeers);
      const res = unwrapRpcEnvelope<{ peers?: DiscoveredIrohPeer[] }>(raw, {
        route: rpcRoutes.discoverIrohPeers,
        throwing: false,
      });
      const found = res?.peers ?? [];
      setPeers(found);
      if (found.length > 0 && !host) {
        setHost(found[0].host);
        setPort(String(found[0].pair_port || 9877));
      }
    } finally {
      setScanning(false);
    }
  }, [host]);

  useEffect(() => {
    void scan();
  }, [scan]);

  const handleSubmit = async () => {
    const cleanHost = host.trim();
    const cleanPin = pin.replace(/\D/g, "");
    if (!cleanHost || cleanPin.length !== 6) {
      setError(t("irohSync.errorPinRequired"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const raw = await call<[string, number, string], unknown>(
        rpcRoutes.joinIrohByPin,
        cleanHost,
        Number(port) || 9877,
        cleanPin,
      );
      const res = unwrapRpcEnvelope<{ success?: boolean; error?: string }>(
        raw,
        {
          route: rpcRoutes.joinIrohByPin,
          throwing: false,
        },
      );
      if (!res?.success) {
        setError(res?.error || t("irohSync.errorJoinFailed"));
        return;
      }
      onPaired();
    } finally {
      setBusy(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("irohSync.pinJoinTitle")}
      strOKButtonText={busy ? t("irohSync.joining") : t("irohSync.join")}
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={busy}
      onOK={handleSubmit}
      onCancel={onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <div style={{ fontSize: 13, opacity: 0.85 }}>
          {t("irohSync.pinJoinDesc")}
        </div>
        {peers.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            {peers.map((peer) => (
              <DialogButton
                key={peer.node_id}
                onClick={() => {
                  setHost(peer.host);
                  setPort(String(peer.pair_port || 9877));
                }}
              >
                {`${peer.name} (${peer.mode}) — ${peer.host}:${peer.pair_port}`}
              </DialogButton>
            ))}
          </div>
        )}
        <DialogButton disabled={scanning} onClick={() => void scan()}>
          {scanning ? t("irohSync.scanning") : t("irohSync.rescanLan")}
        </DialogButton>
        <TextField
          label={t("irohSync.hostLabel")}
          value={host}
          onChange={(e) => setHost(e.target.value)}
        />
        <TextField
          label={t("irohSync.portLabel")}
          value={port}
          onChange={(e) => setPort(e.target.value)}
        />
        <TextField
          label={t("irohSync.pinLabel")}
          value={pin}
          onChange={(e) => setPin(e.target.value)}
        />
        {error && (
          <div role="alert" style={{ color: UI.dangerText, fontSize: 13 }}>
            {error}
          </div>
        )}
      </div>
    </ConfirmModal>
  );
};

const QrWebView: FC<QrWebProps> = ({ web, onPaired, onCancel }) => {
  const { t } = useTranslation();

  useEffect(() => {
    const timer = window.setInterval(() => {
      void (async () => {
        const raw = await call<[], unknown>(rpcRoutes.getIrohSyncStatus);
        const st = unwrapRpcEnvelope<{ paired?: boolean }>(raw, {
          route: rpcRoutes.getIrohSyncStatus,
          throwing: false,
        });
        if (st?.paired) onPaired();
      })();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [onPaired]);

  const svgSrc = `data:image/svg+xml;utf8,${encodeURIComponent(web.qr_svg)}`;

  return (
    <ConfirmModal
      strTitle={t("irohSync.qrModalTitle")}
      strOKButtonText={t("common.cancel")}
      bAlertDialog
      onOK={onCancel}
      onCancel={onCancel}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: "10px",
        }}
      >
        <div style={{ fontSize: 13, opacity: 0.85, textAlign: "center" }}>
          {t("irohSync.qrModalDesc")}
        </div>
        <img
          src={svgSrc}
          alt={t("irohSync.qrModalTitle")}
          style={{
            width: 196,
            height: 196,
            background: "#fff",
            borderRadius: 8,
            padding: 6,
          }}
        />
        <div
          style={{
            fontFamily: "monospace",
            fontSize: 11,
            wordBreak: "break-all",
            opacity: 0.85,
            textAlign: "center",
          }}
        >
          {web.url}
        </div>
      </div>
    </ConfirmModal>
  );
};

export const IrohPairModal: FC<Props> = (props) => {
  const { t } = useTranslation();
  if (props.mode === "join-pin") return <JoinByPinView {...props} />;
  if (props.mode === "qr-web") return <QrWebView {...props} />;

  const spacedPin = `${props.session.pin.slice(0, 3)} ${props.session.pin.slice(
    3,
  )}`;
  const addrList = props.session.hosts
    .map((h) => `${h}:${props.session.port}`)
    .join(", ");

  return (
    <ConfirmModal
      strTitle={t("irohSync.showPinTitle")}
      strOKButtonText={t("common.ok")}
      bAlertDialog
      onOK={props.onCancel}
      onCancel={props.onCancel}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: "10px",
        }}
      >
        <div style={{ fontSize: 13, opacity: 0.85, textAlign: "center" }}>
          {t("irohSync.showPinDesc")}
        </div>
        <div
          style={{
            fontFamily: "monospace",
            fontSize: 32,
            fontWeight: 700,
            letterSpacing: "4px",
            padding: "10px 20px",
            borderRadius: "8px",
            background: "rgba(0,0,0,0.4)",
          }}
        >
          {spacedPin}
        </div>
        <div style={{ fontFamily: "monospace", fontSize: 12, opacity: 0.8 }}>
          {addrList}
        </div>
      </div>
    </ConfirmModal>
  );
};
