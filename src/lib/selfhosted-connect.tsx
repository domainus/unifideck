/**
 * Self-Hosted Store sign-in — modal promise wrapper.
 */
import { call } from "@decky/api";
import { showModal } from "@decky/ui";

import { rpcRoutes } from "../api/rpc-routes";
import { unwrapRpcEnvelope } from "../api/useRPC";
import { SelfHostedCredentialsModal } from "../components/modals/SelfHostedCredentialsModal";
import type { AuthResult } from "../types/api";

const STORE = "selfhosted" as const;

export interface SelfHostedConnectHandlers {
  setBusy: (busy: boolean) => void;
}

export function connectSelfHosted({
  setBusy,
}: SelfHostedConnectHandlers): Promise<AuthResult | null> {
  return new Promise<AuthResult | null>((resolve) => {
    let settled = false;
    const settle = (result: AuthResult | null) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };

    const handle = showModal(
      <SelfHostedCredentialsModal
        onCancel={() => {
          handle?.Close();
          settle(null);
        }}
        onSubmit={async (serverUrl, apiToken, verifySsl) => {
          setBusy(true);
          try {
            const raw = await call<[string, string, boolean], unknown>(
              rpcRoutes.connectSelfhosted,
              serverUrl,
              apiToken,
              verifySsl,
            );
            const result = unwrapRpcEnvelope<AuthResult>(raw, {
              route: rpcRoutes.connectSelfhosted,
              throwing: false,
            });
            if (!result?.success) {
              throw new Error(result?.error ?? "connection_failed");
            }
            handle?.Close();
            settle({ ...result, success: true, store: STORE });
          } finally {
            setBusy(false);
          }
        }}
      />,
    );
  });
}
