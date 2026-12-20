/**
 * IrohTicketModal — modal to either enter a pairing ticket (Join) or display
 * the active pairing ticket (Show/Copy) for Unifideck Peer Save Sync.
 */
import { FC, useState } from "react";
import { ConfirmModal, TextField } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { UI } from "../../lib/ui-colors";

interface JoinProps {
  mode: "join";
  onSubmit: (ticket: string) => Promise<void>;
  onCancel: () => void;
}

interface ShowProps {
  mode: "show";
  ticket: string;
  onCancel: () => void;
}

type Props = JoinProps | ShowProps;

export const IrohTicketModal: FC<Props> = (props) => {
  const { t } = useTranslation();
  const [ticket, setTicket] = useState(
    props.mode === "show" ? props.ticket : "",
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (props.mode === "show") {
    return (
      <ConfirmModal
        strTitle={t("irohSync.ticketModalTitle")}
        strOKButtonText={t("common.ok")}
        bAlertDialog
        onOK={props.onCancel}
        onCancel={props.onCancel}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
          <div style={{ fontSize: 13, opacity: 0.85 }}>
            {t("irohSync.ticketModalDescription")}
          </div>
          <div
            style={{
              fontFamily: "monospace",
              fontSize: 11,
              wordBreak: "break-all",
              padding: "8px",
              borderRadius: "4px",
              background: "rgba(0,0,0,0.35)",
              userSelect: "text",
            }}
          >
            {props.ticket}
          </div>
        </div>
      </ConfirmModal>
    );
  }

  const handleJoin = async () => {
    const trimmed = ticket.trim();
    if (!trimmed) {
      setError(t("irohSync.errorTicketRequired"));
      return;
    }
    setError(null);
    setLoading(true);
    try {
      await props.onSubmit(trimmed);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "";
      setError(msg || t("irohSync.errorJoinFailed"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("irohSync.joinTitle")}
      strOKButtonText={loading ? t("irohSync.joining") : t("irohSync.join")}
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={loading}
      onOK={handleJoin}
      onCancel={props.onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <div style={{ fontSize: 13, opacity: 0.85 }}>
          {t("irohSync.joinDescription")}
        </div>
        <TextField
          label={t("irohSync.ticketLabel")}
          value={ticket}
          onChange={(e) => setTicket(e.target.value)}
        />
        {error && (
          <div
            role="alert"
            style={{ color: UI.dangerText, fontSize: 13, padding: "4px 0" }}
          >
            {error}
          </div>
        )}
      </div>
    </ConfirmModal>
  );
};
