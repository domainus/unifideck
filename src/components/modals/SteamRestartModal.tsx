/** Restart on explicit confirmation after Steam shortcut changes. */
import { FC } from "react";
import { ConfirmModal } from "@decky/ui";
import { useTranslation } from "react-i18next";

/** Props. */
interface Props {
  closeModal?: () => void;
  store?: string;
  /** Why a restart is needed; picks the title. Defaults to a library sync. */
  reason?: "sync" | "cleanup" | "migrate";
}

/**
 * Modal shown after operations that require Steam to
 * restart for changes to apply (shortcut creation, VDF
 * mutation). Offers a Restart-now button that calls
 * `SteamClient.User.StartRestart`.
 *
 * Title + description are derived from `reason`/`store` so a
 * single component covers sync, cleanup, and per-store flows.
 */
export const SteamRestartModal: FC<Props> = ({ closeModal, store, reason }) => {
  const { t } = useTranslation();
  const title =
    reason === "cleanup"
      ? t("confirmModals.steamRestartCleanupTitle")
      : reason === "migrate"
      ? t("restart.migrateTitle")
      : t("restart.title");
  const description =
    reason === "cleanup"
      ? t("confirmModals.steamRestartCleanupDescription")
      : store
      ? t("confirmModals.steamRestartDescriptionStore", { store })
      : t("restart.body");
  return (
    <ConfirmModal
      strTitle={title}
      strDescription={description}
      strOKButtonText={t("restart.confirm")}
      strCancelButtonText={t("restart.later")}
      onOK={async () => {
        const prepareRestart = (
          window as {
            __UNIFIDECK_PREPARE_STEAM_RESTART__?: () => Promise<boolean>;
          }
        ).__UNIFIDECK_PREPARE_STEAM_RESTART__;
        const user = (
          window as {
            SteamClient?: {
              User?: {
                StartRestart?: (force: boolean) => void;
                StartShutdown?: (force: boolean) => void;
              };
            };
          }
        ).SteamClient?.User;
        if (prepareRestart && (user?.StartShutdown || user?.StartRestart)) {
          // The Mac daemon survives Steam and reopens it after this PID exits.
          if (!(await prepareRestart())) return;
          if (user.StartShutdown) user.StartShutdown(false);
          else user.StartRestart?.(false);
        } else if (user?.StartRestart) {
          user.StartRestart(false);
        } else {
          user?.StartShutdown?.(false);
        }
        closeModal?.();
      }}
      onCancel={() => closeModal?.()}
    />
  );
};
