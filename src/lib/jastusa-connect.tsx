/**
 * JAST USA sign-in — credential modal promise wrapper.
 *
 * Follows the exact single-settlement discipline of `gamevault-connect.tsx`
 * so dismissing or completing the modal always settles `useStoreAuth.connect`.
 */
import { call } from "@decky/api";
import { showModal } from "@decky/ui";

import { rpcRoutes } from "../api/rpc-routes";
import { unwrapRpcEnvelope } from "../api/useRPC";
import { JastUsaCredentialsModal } from "../components/modals/JastUsaCredentialsModal";
import type { AuthResult } from "../types/api";

const STORE = "jastusa" as const;

export interface JastUsaConnectHandlers {
  setBusy: (busy: boolean) => void;
}

export function connectJastUsa({
  setBusy,
}: JastUsaConnectHandlers): Promise<AuthResult | null> {
  return new Promise<AuthResult | null>((resolve) => {
    let settled = false;
    const settle = (result: AuthResult | null) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };

    const handle = showModal(
      <JastUsaCredentialsModal
        onCancel={() => {
          handle?.Close();
          settle(null);
        }}
        onSubmit={async (email, password) => {
          setBusy(true);
          try {
            const raw = await call<[string, string], unknown>(
              rpcRoutes.connectJastusa,
              email,
              password,
            );
            const result = unwrapRpcEnvelope<AuthResult>(raw, {
              route: rpcRoutes.connectJastusa,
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
