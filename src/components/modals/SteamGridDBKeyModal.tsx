/**
 * SteamGridDBKeyModal — configure, verify, or remove the user's SteamGridDB API key.
 */
import { FC, useState } from "react";
import { ConfirmModal, DialogButton, TextField } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { UI } from "../../lib/ui-colors";

interface Props {
  hasExistingKey: boolean;
  onSave: (apiKey: string) => Promise<void>;
  onRemove?: () => Promise<void>;
  onCancel: () => void;
}

export const SteamGridDBKeyModal: FC<Props> = ({
  hasExistingKey,
  onSave,
  onRemove,
  onCancel,
}) => {
  const { t } = useTranslation();
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSave = async () => {
    const trimmed = apiKey.trim();
    if (!trimmed) {
      setError(t("steamGridDB.errorKeyRequired"));
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await onSave(trimmed);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "";
      setError(msg || t("steamGridDB.errorInvalidKey"));
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async () => {
    if (!onRemove) return;
    setError(null);
    setBusy(true);
    try {
      await onRemove();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "";
      setError(msg || t("steamGridDB.errorNetwork"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("steamGridDB.modalTitle")}
      strOKButtonText={
        busy ? t("steamGridDB.modalSaving") : t("steamGridDB.modalSave")
      }
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={busy}
      onOK={handleSave}
      onCancel={onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <div style={{ fontSize: 13, opacity: 0.85 }}>
          {t("steamGridDB.modalDescription")}
        </div>
        <TextField
          label={t("steamGridDB.modalKeyLabel")}
          value={apiKey}
          bIsPassword
          onChange={(e) => setApiKey(e.target.value)}
        />
        {hasExistingKey && onRemove && (
          <DialogButton
            disabled={busy}
            onClick={() => void handleRemove()}
            style={{ marginTop: 4 }}
          >
            {t("steamGridDB.removeKey")}
          </DialogButton>
        )}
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
