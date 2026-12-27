/**
 * useGamePlaytime — per-game playtime for the Play section.
 *
 * Fetches our own tracking DB's aggregate for one game via the
 * `get_playtime` RPC (backed by `services/playtime/`), returning the
 * local total, the store's authoritative cross-device total (GOG/Epic,
 * `null` until first synced), and the last-played timestamp.
 *
 * This is the read counterpart to the playtime write path
 * (`notify_game_launched`/`notify_game_stopped` → `GAME_LAUNCHED` →
 * `PlaytimeService`). The Play section previously sourced "Last Played"
 * from Steam's `GetPlaytime` only, which is wrong/empty for non-Steam
 * launcher games — this hook lets the UI prefer our own data.
 *
 * Unlike `useGameSize`, playtime is volatile (it changes after every
 * session ends), so there is no persistent module cache: the hook
 * refetches on each mount. The component is re-mounted whenever the
 * app-details page is opened, so this stays at one round-trip per view.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { call } from "@decky/api";
import { useEventBus } from "../api/event-bus-client";
import { unwrapRpcEnvelope } from "../api/useRPC";
import { rpcRoutes } from "../api/rpc-routes";
import { Events } from "../types/events";
import type { PlaytimeEntry } from "../types/playtime";

const STOP_FALLBACK_REFRESH_MS = 750;

/** True when a backend playtime/stop event targets ``(store, gameId)``. */
export function matchesPlaytimeEvent(
  payload: Record<string, unknown>,
  store: string | null | undefined,
  gameId: string | null | undefined,
): boolean {
  if (!store || !gameId) return false;
  return payload.store === store && payload.game_id === gameId;
}

/**
 * Resolve playtime stats for one game from our tracking DB.
 *
 * @param store — store id (e.g. `"gog"`, `"epic"`), or null/undefined to skip.
 * @param gameId — store-native game id (`Game.id` / `store_game_id`), or
 *   null/undefined to skip.
 * @returns the {@link PlaytimeEntry}, or `undefined` until it resolves /
 *   when skipped. A game we've never recorded resolves to an all-zero entry.
 */
export function useGamePlaytime(
  store: string | null | undefined,
  gameId: string | null | undefined,
): PlaytimeEntry | undefined {
  return useGamePlaytimeState(store, gameId).entry;
}

/**
 * {@link useGamePlaytime}, plus whether the read has finished (resolved or
 * failed). Lets a caller show a placeholder while the read is in flight
 * instead of "Never played", which then flipped to a real date.
 *
 * Re-fetches automatically when `PLAYTIME_UPDATED` or `GAME_STOPPED` fires
 * for this game, keeping the previous value visible during the refresh so
 * the play bar updates live after exiting a session or receiving iroh peer
 * playtime without flickering.
 */
export function useGamePlaytimeState(
  store: string | null | undefined,
  gameId: string | null | undefined,
): { entry: PlaytimeEntry | undefined; settled: boolean } {
  const [state, setState] = useState<{
    entry: PlaytimeEntry | undefined;
    settled: boolean;
  }>({ entry: undefined, settled: false });
  const [refreshTick, setRefreshTick] = useState(0);
  const lastKeyRef = useRef<string>("");
  const stopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearStopTimer = useCallback(() => {
    if (stopTimerRef.current !== null) {
      clearTimeout(stopTimerRef.current);
      stopTimerRef.current = null;
    }
  }, []);

  const onPlaytimeUpdated = useCallback(
    (payload: Record<string, unknown>) => {
      if (!matchesPlaytimeEvent(payload, store, gameId)) return;
      clearStopTimer();
      setRefreshTick((n) => n + 1);
    },
    [store, gameId, clearStopTimer],
  );

  const onGameStopped = useCallback(
    (payload: Record<string, unknown>) => {
      if (!matchesPlaytimeEvent(payload, store, gameId)) return;
      clearStopTimer();
      stopTimerRef.current = setTimeout(() => {
        stopTimerRef.current = null;
        setRefreshTick((n) => n + 1);
      }, STOP_FALLBACK_REFRESH_MS);
    },
    [store, gameId, clearStopTimer],
  );

  useEventBus(Events.PLAYTIME_UPDATED, onPlaytimeUpdated, [store, gameId]);
  useEventBus(Events.GAME_STOPPED, onGameStopped, [store, gameId]);

  useEffect(() => clearStopTimer, [clearStopTimer, store, gameId]);

  useEffect(() => {
    const key = store && gameId ? `${store}:${gameId}` : "";
    const keyChanged = key !== lastKeyRef.current;
    lastKeyRef.current = key;

    if (!store || !gameId) {
      setState({ entry: undefined, settled: true });
      return;
    }
    if (keyChanged) {
      setState({ entry: undefined, settled: false });
    }
    let cancelled = false;
    void call<[string, string], unknown>(rpcRoutes.getPlaytime, store, gameId)
      .then((raw) => {
        if (cancelled) return;
        const data = unwrapRpcEnvelope<PlaytimeEntry>(raw, {
          route: rpcRoutes.getPlaytime,
          throwing: false,
        });
        setState({ entry: data ?? undefined, settled: true });
      })
      .catch(() => {
        /* playtime is best-effort — keep prior entry or undefined */
        if (!cancelled) {
          setState((prev) => ({
            entry: keyChanged ? undefined : prev.entry,
            settled: true,
          }));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [store, gameId, refreshTick]);

  return state;
}
