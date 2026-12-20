/**
 * Pure synchronous state for iroh P2P save sync (zero `@decky/api` imports so
 * low-level Steam-bridge patches and unit tests can import it safely).
 */
import { useEffect, useState } from "react";

export interface IrohStoreSnapshot {
  loaded: boolean;
  enabled: boolean;
  paired: boolean;
  active: boolean;
  trackedSteamIds: ReadonlySet<number>;
}

let state: IrohStoreSnapshot = {
  loaded: false,
  enabled: false,
  paired: false,
  active: false,
  trackedSteamIds: new Set<number>(),
};

const listeners = new Set<() => void>();

function emit(): void {
  for (const fn of Array.from(listeners)) {
    try {
      fn();
    } catch {
      // listener errors never break other subscribers
    }
  }
}

export function updateIrohStoreState(next: Partial<IrohStoreSnapshot>): void {
  const enabled = next.enabled ?? state.enabled;
  const paired = next.paired ?? state.paired;
  state = {
    loaded: next.loaded ?? state.loaded,
    enabled,
    paired,
    active: enabled && paired,
    trackedSteamIds: next.trackedSteamIds ?? state.trackedSteamIds,
  };
  emit();
}

export function getIrohStoreSnapshot(): IrohStoreSnapshot {
  return state;
}

export function isIrohActive(): boolean {
  return state.active;
}

export function isSteamAppTrackedForIroh(appId: unknown): appId is number {
  return (
    typeof appId === "number" &&
    appId > 0 &&
    appId < 2_000_000_000 &&
    state.active &&
    state.trackedSteamIds.has(appId)
  );
}

export function setIrohActiveLocal(enabled: boolean, paired: boolean): void {
  updateIrohStoreState({ loaded: true, enabled, paired });
}

export function setSteamAppTrackedLocal(
  appId: number | string,
  tracked: boolean,
): void {
  const numeric = Number(appId);
  if (!Number.isFinite(numeric) || numeric <= 0) return;
  const next = new Set(state.trackedSteamIds);
  if (tracked) next.add(numeric);
  else next.delete(numeric);
  updateIrohStoreState({ loaded: true, trackedSteamIds: next });
}

export function subscribeIrohStore(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useIrohStore(): IrohStoreSnapshot {
  const [snap, setSnap] = useState<IrohStoreSnapshot>(state);
  useEffect(() => {
    setSnap(state);
    return subscribeIrohStore(() => setSnap(state));
  }, []);
  return snap;
}
