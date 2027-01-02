/**
 * RomM sign-in — modal promise wrapper.
 */
import { call } from "@decky/api";
import { showModal } from "@decky/ui";

import { rpcRoutes } from "../api/rpc-routes";
import { unwrapRpcEnvelope } from "../api/useRPC";
import {
  RommCredentialsModal,
  type RommConnectPayload,
} from "../components/modals/RommCredentialsModal";
import type { AuthResult } from "../types/api";

const STORE = "romm" as const;

export interface RommConnectHandlers {
  setBusy: (busy: boolean) => void;
}

export function connectRomm({
  setBusy,
}: RommConnectHandlers): Promise<AuthResult | null> {
  return new Promise<AuthResult | null>((resolve) => {
    let settled = false;
    const settle = (result: AuthResult | null) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };

    const handle = showModal(
      <RommCredentialsModal
        onCancel={() => {
          handle?.Close();
          settle(null);
        }}
        onSubmit={async (payload: RommConnectPayload) => {
          setBusy(true);
          try {
            const raw = await call<
              [string, string, string, string, string, string, boolean],
              unknown
            >(
              rpcRoutes.connectRomm,
              payload.serverUrl,
              payload.authMode,
              payload.apiToken,
              payload.pairingCode,
              payload.username,
              payload.password,
              payload.verifySsl,
            );
            const result = unwrapRpcEnvelope<AuthResult>(raw, {
              route: rpcRoutes.connectRomm,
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
