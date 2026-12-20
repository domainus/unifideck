/**
 * JastUsaCredentialsModal — email & password sign-in form for JAST USA.
 */
import { FC, useState } from "react";
import { ConfirmModal, TextField } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { UI } from "../../lib/ui-colors";

interface Props {
  onSubmit: (email: string, password: string) => Promise<void>;
  onCancel: () => void;
  initialEmail?: string;
}

export const JastUsaCredentialsModal: FC<Props> = ({
  onSubmit,
  onCancel,
  initialEmail = "",
}) => {
  const { t } = useTranslation();
  const [email, setEmail] = useState(initialEmail);
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleConnect = async () => {
    const trimmed = email.trim();
    if (!trimmed || !trimmed.includes("@")) {
      setError(t("jastusa.errorEmailRequired"));
      return;
    }
    if (!password) {
      setError(t("jastusa.errorPasswordRequired"));
      return;
    }

    setError(null);
    setLoading(true);
    try {
      await onSubmit(trimmed, password);
    } catch (err: unknown) {
      console.error("[JAST USA] connect failed:", err);
      const msg = err instanceof Error ? err.message : "";
      setError(
        msg === "invalid_credentials"
          ? t("jastusa.errorInvalidCredentials")
          : t("jastusa.errorConnection"),
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("jastusa.connectTitle")}
      strOKButtonText={loading ? t("jastusa.connecting") : t("jastusa.connect")}
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={loading}
      onOK={handleConnect}
      onCancel={onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <TextField
          label={t("jastusa.email")}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />
        <TextField
          label={t("jastusa.password")}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          {...{ type: "password" }}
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
