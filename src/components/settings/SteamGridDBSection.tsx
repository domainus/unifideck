/**
 * SteamGridDBSection — QAM / Millennium settings panel for optional SteamGridDB
 * artwork retrieval (icons, logos, heroes, portrait & landscape grids).
 *
 * Retrieval is opt-in and gated on configuring a verified SteamGridDB API key
 * first. Once enabled, users can toggle SteamGridDB retrieval per store and
 * trigger a missing-artwork backfill across enabled stores.
 */
import {
  FC,
  useCallback,
  useEffect,
  useState,
  useSyncExternalStore,
} from "react";
import { call } from "@decky/api";
import { ButtonItem, Field, ToggleField, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { useSync } from "../../contexts/SyncContext";
import { storeInfoStore } from "../../stores/store-info-store";
import type { StoreId } from "../../types/api";
import { STORE_VISUALS } from "../../types/store";
import { SteamGridDBKeyModal } from "../modals/SteamGridDBKeyModal";
import { PanelSection, PanelSectionRow } from "../shared/QamSection";

export interface SteamGridDBConfig {
  success?: boolean;
  has_api_key: boolean;
  masked_api_key: string;
  enabled: boolean;
  stores: Record<string, boolean>;
  error?: string;
}

interface ValidateKeyResponse {
  success?: boolean;
  valid?: boolean;
  error?: string | null;
}

export const SteamGridDBSection: FC = () => {
  const { t } = useTranslation();
  const sync = useSync();
  const { stores: registeredStores } = useSyncExternalStore(
    storeInfoStore.subscribe,
    storeInfoStore.getSnapshot,
  );
  const [cfg, setCfg] = useState<SteamGridDBConfig | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchConfig = useCallback(async () => {
    try {
      const raw = await call<[], unknown>(rpcRoutes.getSteamGridDbConfig);
      const data = unwrapRpcEnvelope<SteamGridDBConfig>(raw, {
        route: rpcRoutes.getSteamGridDbConfig,
        throwing: false,
      });
      if (data) setCfg(data);
    } catch {
      // Best-effort QAM panel; keep previous state if backend busy.
    }
  }, []);

  useEffect(() => {
    void fetchConfig();
  }, [fetchConfig]);

  if (!cfg) return null;

  const updateConfig = async (
    apiKey: string | null,
    enabled: boolean | null,
    stores: Record<string, boolean> | null,
  ): Promise<SteamGridDBConfig | null> => {
    const previous = cfg;
    setCfg((cur) => {
      if (!cur) return cur;
      const nextHasKey =
        apiKey !== null ? apiKey.trim().length > 0 : cur.has_api_key;
      return {
        ...cur,
        has_api_key: nextHasKey,
        enabled: nextHasKey ? enabled ?? cur.enabled : false,
        stores: stores ? { ...cur.stores, ...stores } : cur.stores,
      };
    });
    setBusy(true);
    try {
      const raw = await call<
        [string | null, boolean | null, Record<string, boolean> | null],
        unknown
      >(rpcRoutes.setSteamGridDbConfig, apiKey, enabled, stores);
      const data = unwrapRpcEnvelope<SteamGridDBConfig>(raw, {
        route: rpcRoutes.setSteamGridDbConfig,
        throwing: false,
      });
      if (data && data.success !== false) {
        setCfg(data);
        return data;
      }
      setCfg(previous);
      return null;
    } catch {
      setCfg(previous);
      return null;
    } finally {
      setBusy(false);
    }
  };

  const openKeyModal = () => {
    const handle = showModal(
      <SteamGridDBKeyModal
        hasExistingKey={cfg.has_api_key}
        onCancel={() => handle?.Close()}
        onSave={async (key) => {
          const checkRaw = await call<[string], unknown>(
            rpcRoutes.validateSteamGridDbKey,
            key,
          );
          const check = unwrapRpcEnvelope<ValidateKeyResponse>(checkRaw, {
            route: rpcRoutes.validateSteamGridDbKey,
            throwing: false,
          });
          if (!check?.valid) {
            throw new Error(
              check?.error === "network_error"
                ? t("steamGridDB.errorNetwork")
                : t("steamGridDB.errorInvalidKey"),
            );
          }
          const saved = await updateConfig(key, null, null);
          if (!saved) {
            throw new Error(t("steamGridDB.errorNetwork"));
          }
          handle?.Close();
        }}
        onRemove={async () => {
          await updateConfig("", false, null);
          handle?.Close();
        }}
      />,
    );
  };

  const storeList: Array<{ id: StoreId; label: string }> =
    registeredStores.length > 0
      ? registeredStores.map((s) => ({
          id: s.name as StoreId,
          label:
            s.display_name ||
            STORE_VISUALS[s.name as StoreId]?.display_name ||
            s.name,
        }))
      : (Object.keys(STORE_VISUALS) as StoreId[])
          .filter((id) => id !== ("steam" as StoreId))
          .map((id) => ({ id, label: STORE_VISUALS[id].display_name }));

  const enabledStoreIds = storeList
    .filter((s) => cfg.stores[s.id] !== false)
    .map((s) => s.id);

  return (
    <PanelSection title={t("steamGridDB.sectionTitle")}>
      <PanelSectionRow>
        <Field
          label={t("steamGridDB.apiKeyLabel")}
          description={
            cfg.has_api_key
              ? t("steamGridDB.apiKeyConfigured", {
                  masked: cfg.masked_api_key,
                })
              : t("steamGridDB.apiKeyMissing")
          }
          bottomSeparator="none"
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={busy} onClick={openKeyModal}>
          {cfg.has_api_key
            ? t("steamGridDB.updateKey")
            : t("steamGridDB.configureKey")}
        </ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label={t("steamGridDB.enableLabel")}
          description={
            cfg.has_api_key
              ? t("steamGridDB.enableDesc")
              : t("steamGridDB.enableRequiresKey")
          }
          checked={cfg.enabled && cfg.has_api_key}
          disabled={busy || !cfg.has_api_key}
          onChange={(on: boolean) => void updateConfig(null, on, null)}
        />
      </PanelSectionRow>
      {cfg.has_api_key && cfg.enabled && (
        <>
          {storeList.map((store) => (
            <PanelSectionRow key={store.id}>
              <ToggleField
                label={store.label}
                description={t("steamGridDB.storeToggleDesc", {
                  store: store.label,
                })}
                checked={cfg.stores[store.id] !== false}
                disabled={busy}
                onChange={(on: boolean) =>
                  void updateConfig(null, null, { [store.id]: on })
                }
              />
            </PanelSectionRow>
          ))}
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              disabled={busy || sync.isSyncing || enabledStoreIds.length === 0}
              onClick={() =>
                void sync.syncImages(enabledStoreIds, { replace: false })
              }
            >
              {t("steamGridDB.fetchMissingNow")}
            </ButtonItem>
          </PanelSectionRow>
        </>
      )}
    </PanelSection>
  );
};
