/**
 * RommCredentialsModal — RomM 5.x sign-in form (pairing code, API token, or Basic).
 */
import { FC, useState } from "react";
import {
  ConfirmModal,
  Dropdown,
  Field,
  TextField,
  ToggleField,
} from "@decky/ui";
import { useTranslation } from "react-i18next";

import { UI } from "../../lib/ui-colors";

export type RommAuthMode = "pairing" | "token" | "basic";

export interface RommConnectPayload {
  serverUrl: string;
  authMode: RommAuthMode;
  apiToken: string;
  pairingCode: string;
  username: string;
  password: string;
  verifySsl: boolean;
}

interface Props {
  onSubmit: (payload: RommConnectPayload) => Promise<void>;
  onCancel: () => void;
  initialServerUrl?: string;
}

export const RommCredentialsModal: FC<Props> = ({
  onSubmit,
  onCancel,
  initialServerUrl = "",
}) => {
  const { t } = useTranslation();
  const [serverUrl, setServerUrl] = useState(initialServerUrl);
  const [authMode, setAuthMode] = useState<RommAuthMode>("token");
  const [apiToken, setApiToken] = useState("");
  const [pairingCode, setPairingCode] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [verifySsl, setVerifySsl] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const authOptions = [
    { data: "token" as RommAuthMode, label: t("romm.modeToken") },
    { data: "pairing" as RommAuthMode, label: t("romm.modePairing") },
    { data: "basic" as RommAuthMode, label: t("romm.modeBasic") },
  ];

  const handleConnect = async () => {
    const trimmed = serverUrl.trim();
    if (!trimmed) {
      setError(t("romm.errorUrlRequired"));
      return;
    }
    if (authMode === "token" && !apiToken.trim()) {
      setError(t("romm.errorTokenRequired"));
      return;
    }
    if (authMode === "pairing" && !pairingCode.trim()) {
      setError(t("romm.errorPairingRequired"));
      return;
    }
    if (authMode === "basic" && (!username.trim() || !password)) {
      setError(t("romm.errorCredentialsRequired"));
      return;
    }

    setError(null);
    setLoading(true);
    try {
      await onSubmit({
        serverUrl: trimmed,
        authMode,
        apiToken: apiToken.trim(),
        pairingCode: pairingCode.trim(),
        username: username.trim(),
        password,
        verifySsl,
      });
    } catch (err: unknown) {
      console.error("[RomM] connect failed:", err);
      const msg = err instanceof Error ? err.message : "";
      setError(
        msg === "invalid_credentials"
          ? t("romm.errorInvalidCredentials")
          : t("romm.errorConnection"),
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <ConfirmModal
      strTitle={t("romm.connectTitle")}
      strOKButtonText={loading ? t("romm.connecting") : t("romm.connect")}
      strCancelButtonText={t("common.cancel")}
      bOKDisabled={loading}
      onOK={handleConnect}
      onCancel={onCancel}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
        <TextField
          label={t("romm.serverUrl")}
          value={serverUrl}
          onChange={(e) => setServerUrl(e.target.value)}
        />
        <Field label={t("romm.authMethod")}>
          <Dropdown
            rgOptions={authOptions}
            selectedOption={authMode}
            onChange={(opt) => setAuthMode(opt.data as RommAuthMode)}
          />
        </Field>
        {authMode === "token" && (
          <TextField
            label={t("romm.apiToken")}
            value={apiToken}
            onChange={(e) => setApiToken(e.target.value)}
            {...{ type: "password" }}
          />
        )}
        {authMode === "pairing" && (
          <TextField
            label={t("romm.pairingCode")}
            value={pairingCode}
            onChange={(e) => setPairingCode(e.target.value)}
          />
        )}
        {authMode === "basic" && (
          <>
            <TextField
              label={t("romm.username")}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
            <TextField
              label={t("romm.password")}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              {...{ type: "password" }}
            />
          </>
        )}
        <ToggleField
          label={t("romm.verifySsl")}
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
