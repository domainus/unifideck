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
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { call } from "@decky/api";
import { ButtonItem, Dropdown, Field, ToggleField, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { useSync } from "../../contexts/SyncContext";
import { storeInfoStore } from "../../stores/store-info-store";
import type { StoreId } from "../../types/api";
import { STORE_VISUALS } from "../../types/store";
import { TEXT_MIN, UI } from "../../lib/ui-colors";
import { ReplaceImagesConfirmModal } from "../modals/ReplaceImagesConfirmModal";
import { SteamGridDBKeyModal } from "../modals/SteamGridDBKeyModal";
import { PanelSection, PanelSectionRow } from "../shared/QamSection";

const TERMINAL_STATUSES = new Set(["idle", "complete", "error", "cancelled"]);

const SGDB_LANGUAGE_OPTIONS: ReadonlyArray<{ code: string; label: string }> = [
  { code: "en", label: "English" },
  { code: "ja", label: "日本語 (Japanese)" },
  { code: "zh", label: "中文 (Chinese)" },
  { code: "ko", label: "한국어 (Korean)" },
  { code: "fr", label: "Français (French)" },
  { code: "de", label: "Deutsch (German)" },
  { code: "es", label: "Español (Spanish)" },
  { code: "pt", label: "Português (Portuguese)" },
  { code: "ru", label: "Русский (Russian)" },
  { code: "it", label: "Italiano (Italian)" },
  { code: "pl", label: "Polski (Polish)" },
];

export interface SteamGridDBConfig {
  success?: boolean;
  has_api_key: boolean;
  masked_api_key: string;
  enabled: boolean;
  language?: string;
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
  const [fetchDone, setFetchDone] = useState(false);
  const wasSyncingRef = useRef(false);

  useEffect(() => {
    if (sync.isSyncing) {
      wasSyncingRef.current = true;
      setFetchDone(false);
    } else if (wasSyncingRef.current) {
      wasSyncingRef.current = false;
      setFetchDone(true);
    }
  }, [sync.isSyncing]);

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
    language: string | null = null,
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
        language: language ?? cur.language ?? "en",
        stores: stores ? { ...cur.stores, ...stores } : cur.stores,
      };
    });
    setBusy(true);
    try {
      const raw = await call<
        [
          string | null,
          boolean | null,
          Record<string, boolean> | null,
          string | null,
        ],
        unknown
      >(rpcRoutes.setSteamGridDbConfig, apiKey, enabled, stores, language);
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

  const progress = sync.progress;
  const hasLiveProgress =
    progress != null && !TERMINAL_STATUSES.has(progress.status);
  const showProgress = sync.isSyncing;
  const artworkTotal = hasLiveProgress ? progress?.artwork_total ?? 0 : 0;
  const artworkSynced = hasLiveProgress ? progress?.artwork_synced ?? 0 : 0;
  const pct = !hasLiveProgress
    ? 0
    : artworkTotal > 0
    ? Math.min(100, Math.round((artworkSynced / artworkTotal) * 100))
    : Math.round(progress?.progress_percent ?? 0);
  const progressLabel =
    hasLiveProgress && progress?.current_game?.label
      ? t(progress.current_game.label, progress.current_game.values ?? {})
      : t("steamGridDB.fetching");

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
          <PanelSectionRow>
            <Field
              label={t("steamGridDB.languageLabel")}
              description={t("steamGridDB.languageDesc")}
              bottomSeparator="none"
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <Dropdown
              rgOptions={[
                ...SGDB_LANGUAGE_OPTIONS.map((opt) => ({
                  data: opt.code,
                  label: opt.label,
                })),
                {
                  data: "any",
                  label: t("steamGridDB.languageAny"),
                },
              ]}
              selectedOption={cfg.language || "en"}
              disabled={busy}
              onChange={(opt) =>
                void updateConfig(null, null, null, String(opt.data))
              }
            />
          </PanelSectionRow>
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
              onClick={() => {
                setFetchDone(false);
                void sync.syncImages(enabledStoreIds, { replace: false });
              }}
            >
              {sync.isSyncing
                ? t("steamGridDB.fetching")
                : t("steamGridDB.fetchMissingNow")}
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              disabled={busy || sync.isSyncing || enabledStoreIds.length === 0}
              onClick={() => {
                showModal(
                  <ReplaceImagesConfirmModal
                    store={t("steamGridDB.sectionTitle")}
                    onConfirm={() => {
                      setFetchDone(false);
                      void sync.syncImages(enabledStoreIds, { replace: true });
                    }}
                    closeModal={() => {}}
                  />,
                );
              }}
            >
              {t("storeConnections.replaceImages")}
            </ButtonItem>
          </PanelSectionRow>
          {showProgress && (
            <>
              <PanelSectionRow>
                <div
                  className="unifideck-sgdb-progress"
                  style={{ fontSize: 12, width: "100%" }}
                >
                  <div style={{ marginBottom: 4, opacity: 0.9 }}>
                    {progressLabel}
                  </div>
                  <div
                    role="progressbar"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={pct}
                    className="unifideck-sgdb-progress-track"
                    style={{
                      width: "100%",
                      height: 5,
                      backgroundColor: UI.fillSoft,
                      borderRadius: 999,
                      overflow: "hidden",
                    }}
                  >
                    <div
                      className="unifideck-sgdb-progress-fill"
                      style={{
                        width: `${Math.max(pct, hasLiveProgress ? 0 : 12)}%`,
                        height: "100%",
                        backgroundColor: UI.amber,
                        transition: "width 0.25s ease",
                      }}
                    />
                  </div>
                  <div
                    style={{
                      marginTop: 5,
                      fontSize: TEXT_MIN,
                      opacity: 0.78,
                      display: "flex",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <span>
                      {artworkTotal > 0
                        ? t("librarySync.artworkDownloaded", {
                            synced: artworkSynced,
                            total: artworkTotal,
                          })
                        : t("steamGridDB.fetching")}
                    </span>
                    <span>{pct}%</span>
                  </div>
                  <div
                    style={{
                      marginTop: 4,
                      fontSize: TEXT_MIN,
                      color: UI.muted,
                    }}
                  >
                    {t("steamGridDB.backgroundNote")}
                  </div>
                </div>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={sync.isCancelling}
                  onClick={() => void sync.cancelSync()}
                >
                  {sync.isCancelling
                    ? t("librarySync.cancelling", "Cancelling…")
                    : t("steamGridDB.cancelFetch")}
                </ButtonItem>
              </PanelSectionRow>
            </>
          )}
          {!showProgress && fetchDone && (
            <PanelSectionRow>
              <div
                style={{
                  fontSize: TEXT_MIN,
                  color: UI.green,
                  padding: "2px 0",
                }}
              >
                {t("sync.completed")}
              </div>
            </PanelSectionRow>
          )}
        </>
      )}
    </PanelSection>
  );
};
