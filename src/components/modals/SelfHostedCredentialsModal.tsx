/**
 * SelfHostedCredentialsModal — server URL & optional API token form.
 */
import { FC, useState } from "react";
import { ConfirmModal, TextField, ToggleField } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { UI } from "../../lib/ui-colors";

interface Props {
  onSubmit: (
    serverUrl: string,
    apiToken: string,
    verifySsl: boolean,
  ) => Promise<void>;
  onCancel: () => void;
  initialServerUrl?: string;
}

export const SelfHostedCredentialsModal: FC<Props> = ({
  onSubmit,
  onCancel,
  initialServerUrl = "",
}) => {
  const { t } = useTranslation();
  const [serverUrl, setServerUrl] = useState(initialServerUrl);
  const [apiToken, setApiToken] = useState("");
  const [verifySsl, setVerifySsl] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleConnect = async () => {
    const trimmed = serverUrl.trim();
    if (!trimmed) {
      setError(t("selfhosted.errorUrlRequired"));
      return;
    }

    setError(null);
    setLoading(true);
    try {
      await onSubmit(trimmed, apiToken.trim(), verifySsl);
    } catch (err: unknown) {
      console.error("[Self-Hosted] connect failed:", err);
      const msg = err instanceof Error ? err.message : "";
      setError(
        msg === "invalid_credentials"
          ? t("selfhosted.errorInvalidToken")
          : t("selfhosted.errorConnection"),
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("selfhosted.connectTitle")}
      strOKButtonText={
        loading ? t("selfhosted.connecting") : t("selfhosted.connect")
      }
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={loading}
      onOK={handleConnect}
      onCancel={onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <TextField
          label={t("selfhosted.serverUrl")}
          value={serverUrl}
          onChange={(e) => setServerUrl(e.target.value)}
        />
        <TextField
          label={t("selfhosted.apiToken")}
          value={apiToken}
          onChange={(e) => setApiToken(e.target.value)}
          {...{ type: "password" }}
        />
        <ToggleField
          label={t("selfhosted.verifySsl")}
          checked={verifySsl}
          onChange={(checked) => setVerifySsl(checked)}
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
