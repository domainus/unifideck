/**
 * Reactive cache + backend hydration for iroh P2P save-sync state.
 */
import { call } from "@decky/api";
import { rpcRoutes } from "../api/rpc-routes";
import { unwrapRpcEnvelope } from "../api/useRPC";
import { updateIrohStoreState } from "./iroh-state";

export {
  getIrohStoreSnapshot,
  isIrohActive,
  isSteamAppTrackedForIroh,
  setIrohActiveLocal,
  setSteamAppTrackedLocal,
  subscribeIrohStore,
  useIrohStore,
  type IrohStoreSnapshot,
} from "./iroh-state";

interface IrohStatusPayload {
  enabled?: boolean;
  paired?: boolean;
}

interface SteamGamesPayload {
  games?: Array<{ app_id: string; tracked: boolean }>;
}

export async function refreshIrohStore(): Promise<void> {
  try {
    const rawStatus = await call<[], unknown>(rpcRoutes.getIrohSyncStatus);
    const status = unwrapRpcEnvelope<IrohStatusPayload>(rawStatus, {
      route: rpcRoutes.getIrohSyncStatus,
      throwing: false,
    });
    const enabled = Boolean(status?.enabled);
    const paired = Boolean(status?.paired);
    const tracked = new Set<number>();
    if (enabled && paired) {
      const rawGames = await call<[], unknown>(rpcRoutes.listIrohSteamGames);
      const gamesRes = unwrapRpcEnvelope<SteamGamesPayload>(rawGames, {
        route: rpcRoutes.listIrohSteamGames,
        throwing: false,
      });
      for (const g of gamesRes?.games ?? []) {
        if (g.tracked) {
          const id = Number(g.app_id);
          if (Number.isFinite(id) && id > 0) tracked.add(id);
        }
      }
    }
    updateIrohStoreState({
      loaded: true,
      enabled,
      paired,
      trackedSteamIds: tracked,
    });
  } catch {
    // Backend not ready yet; keep previous snapshot
  }
}
