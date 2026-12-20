/**
 * IrohSteamGamesModal — select installed native Steam games (without Steam Cloud)
 * to sync via iroh, inspect/override their save folders, and trigger manual Pull/Push.
 */
import { FC, useCallback, useEffect, useState } from "react";
import { call } from "@decky/api";
import { ConfirmModal, DialogButton, ToggleField, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";

import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { setSteamAppTrackedLocal } from "../../stores/iroh-store";
import { IrohHistoryModal } from "./IrohHistoryModal";
import { StoragePathPicker } from "./StoragePathPicker";

export interface IrohSteamGameRow {
  app_id: string;
  title: string;
  installed: boolean;
  tracked: boolean;
  has_steam_cloud?: boolean;
  save_path: string;
}

interface Props {
  onClose: () => void;
}

export const IrohSteamGamesModal: FC<Props> = ({ onClose }) => {
  const { t } = useTranslation();
  const [games, setGames] = useState<IrohSteamGameRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [onlyNoCloud, setOnlyNoCloud] = useState(true);

  const loadGames = useCallback(async () => {
    setLoading(true);
    try {
      const raw = await call<[], unknown>(rpcRoutes.listIrohSteamGames);
      const res = unwrapRpcEnvelope<{ games?: IrohSteamGameRow[] }>(raw, {
        route: rpcRoutes.listIrohSteamGames,
        throwing: false,
      });
      setGames(res?.games ?? []);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadGames();
  }, [loadGames]);

  const toggleTracked = async (game: IrohSteamGameRow, tracked: boolean) => {
    setBusyId(game.app_id);
    try {
      await call<[string, boolean, string, string], unknown>(
        rpcRoutes.setIrohSteamGameTracked,
        game.app_id,
        tracked,
        game.title,
        game.save_path,
      );
      setSteamAppTrackedLocal(game.app_id, tracked);
      await loadGames();
    } finally {
      setBusyId(null);
    }
  };

  const pickSaveFolder = (game: IrohSteamGameRow) => {
    const startPath = game.save_path || "/home/deck";
    const handle = showModal(
      <ConfirmModal
        strTitle={t("irohSync.pickFolderTitle", { title: game.title })}
        strCancelButtonText={t("common.cancel")}
        bHideCloseIcon={false}
        onCancel={() => handle?.Close()}
      >
        <StoragePathPicker
          startPath={startPath}
          onConfirm={(chosen) => {
            handle?.Close();
            void (async () => {
              setBusyId(game.app_id);
              try {
                await call<[string, boolean, string, string], unknown>(
                  rpcRoutes.setIrohSteamGameTracked,
                  game.app_id,
                  true,
                  game.title,
                  chosen,
                );
                setSteamAppTrackedLocal(game.app_id, true);
                await loadGames();
              } finally {
                setBusyId(null);
              }
            })();
          }}
        />
      </ConfirmModal>,
    );
  };

  const triggerSync = async (game: IrohSteamGameRow, dir: "pull" | "push") => {
    setBusyId(game.app_id);
    try {
      if (dir === "pull") {
        await call<[string, string, boolean], unknown>(
          rpcRoutes.cloudSavePull,
          "steam",
          game.app_id,
          true,
        );
      } else {
        await call<[string, string], unknown>(
          rpcRoutes.cloudSavePush,
          "steam",
          game.app_id,
        );
      }
    } finally {
      setBusyId(null);
    }
  };

  const openHistory = (game: IrohSteamGameRow) => {
    const handle = showModal(
      <IrohHistoryModal
        store="steam"
        gameId={game.app_id}
        title={game.title}
        onClose={() => handle?.Close()}
      />,
    );
  };

  const noCloudCount = games.filter((g) => g.has_steam_cloud === false).length;
  const visibleGames =
    onlyNoCloud && noCloudCount > 0
      ? games.filter((g) => g.tracked || g.has_steam_cloud === false)
      : games;

  return (
    <ConfirmModal
      strTitle={t("irohSync.steamGamesTitle")}
      strOKButtonText={t("common.ok")}
      bAlertDialog
      onOK={onClose}
      onCancel={onClose}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "8px",
          maxHeight: "360px",
          overflowY: "auto",
        }}
      >
        <div style={{ fontSize: 13, opacity: 0.85 }}>
          {t("irohSync.steamGamesDesc")}
        </div>
        {!loading && games.length > 0 && noCloudCount > 0 && (
          <ToggleField
            label={t("irohSync.filterNoSteamCloud", {
              count: noCloudCount,
              total: games.length,
            })}
            checked={onlyNoCloud}
            onChange={(on: boolean) => setOnlyNoCloud(on)}
          />
        )}
        {loading && (
          <div style={{ fontSize: 13 }}>{t("irohSync.loadingSteamGames")}</div>
        )}
        {!loading && visibleGames.length === 0 && (
          <div style={{ fontSize: 13, opacity: 0.75 }}>
            {t("irohSync.noSteamGames")}
          </div>
        )}
        {visibleGames.map((game) => {
          const cloudTag =
            game.has_steam_cloud === false
              ? t("irohSync.badgeNoSteamCloud")
              : game.has_steam_cloud === true
              ? t("irohSync.badgeHasSteamCloud")
              : "";
          const baseDesc = game.tracked
            ? game.save_path || t("irohSync.savePathUnresolved")
            : `AppID ${game.app_id}`;
          const description = cloudTag ? `${cloudTag} · ${baseDesc}` : baseDesc;
          return (
            <div
              key={game.app_id}
              style={{
                padding: "6px 8px",
                borderRadius: "6px",
                background: "rgba(255,255,255,0.04)",
              }}
            >
              <ToggleField
                label={game.title}
                description={description}
                checked={game.tracked}
                disabled={busyId === game.app_id}
                onChange={(on: boolean) => void toggleTracked(game, on)}
              />
              {game.tracked && (
                <div style={{ display: "flex", gap: "6px", marginTop: "4px" }}>
                  <DialogButton
                    disabled={busyId === game.app_id}
                    onClick={() => pickSaveFolder(game)}
                  >
                    {t("irohSync.setFolder")}
                  </DialogButton>
                  <DialogButton
                    disabled={busyId === game.app_id || !game.save_path}
                    onClick={() => void triggerSync(game, "pull")}
                  >
                    {t("irohSync.pullNow")}
                  </DialogButton>
                  <DialogButton
                    disabled={busyId === game.app_id || !game.save_path}
                    onClick={() => void triggerSync(game, "push")}
                  >
                    {t("irohSync.pushNow")}
                  </DialogButton>
                  <DialogButton
                    disabled={busyId === game.app_id || !game.save_path}
                    onClick={() => openHistory(game)}
                  >
                    {t("irohSync.historyButton")}
                  </DialogButton>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </ConfirmModal>
  );
};
