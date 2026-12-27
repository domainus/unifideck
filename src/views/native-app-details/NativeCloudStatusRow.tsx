/**
 * NativeCloudStatusRow: "CLOUD SAVES: UP TO DATE" under the play bar.
 *
 * Steam shows "STEAM CLOUD: UP TO DATE" under the play bar of a Steam
 * game with Steam Cloud. This is the same row (Steam's `CloudStatusRow`
 * markup and status words) for our store's cloud saves, from our status
 * (`useCloudSaveView`). It is focusable, and selecting it opens our
 * Download / Upload dialog. Hidden for a store or game without cloud saves.
 *
 * An installed Xbox PC game gets a plain line with no action
 * (`useXboxSaveStatus`). Its runtime syncs inside the game, and Unifideck never
 * pushes a save from outside it, so there is nothing to select.
 */
import { FC, ReactNode, useCallback, useEffect, useState } from "react";
import { Focusable, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";
import type { IconType } from "react-icons";
import { FaCloud, FaSyncAlt } from "react-icons/fa";
import { useGameInfo } from "../../hooks/useGameInfo";
import {
  cloudSaveViewLine,
  useCloudSaveView,
} from "../../hooks/useCloudSaveView";
import { useCloudSaveStatus } from "../../hooks/useCloudSaveStatus";
import type { CloudLine } from "../../lib/cloud-save-line";
import {
  cx,
  getNativeClasses,
  steamText,
} from "../../lib/steam-bridge/native-app-details";
import {
  usesXboxSaveLine,
  useXboxSaveStatus,
  xboxSaveLine,
} from "../../hooks/useXboxSaveStatus";
import { useIrohStore } from "../../stores/iroh-store";
import { IrohSteamGameModal } from "../../components/modals/IrohSteamGameModal";
import type { Game } from "../../types/api";
import {
  handleFloatingCloudScrollIntoView,
  observeFloatingCloudRow,
} from "./cloud-row-layout";

/** First class of a CSS-module name, for a selector. */
function selectorOf(name: string | undefined): string {
  const first = (name ?? "").split(" ")[0];
  return first ? `.${first}` : "";
}

const ROW_MARKER = "unifideck-cloud-row";

/**
 * Keep the line's colours when it has focus. Steam styles a focused
 * `CloudStatusRow` for its own problem state (a white pill with black
 * text, `.gpfocus .CloudStatusLabel`), which on our transparent line left
 * black text on a dark page. The resting colours are read once from the
 * rendered line (whatever Steam or a theme computed) into CSS variables,
 * and the focused line keeps them. Steam's focus ring marks the focus.
 */
function useRestingColours(
  el: HTMLElement | null,
  labelSel: string,
  iconSel: string,
  /** Changes whenever the line's state does (problem / in sync / ...), so
   *  the colours are read again; a single read kept the old state's red or
   *  green on a focused line after the state changed. */
  stateKey: string,
) {
  useEffect(() => {
    if (!el) return;
    const view = el.ownerDocument.defaultView;
    const label = labelSel ? el.querySelector(labelSel) : null;
    const icon = iconSel ? el.querySelector(iconSel) : null;
    // The line may have focus when its state changes. Its focused colours
    // are the pinned (old) ones, so read with the focus class lifted for
    // the duration of this synchronous read; no frame is painted between.
    const focused = el.classList.contains("gpfocus");
    if (focused) el.classList.remove("gpfocus");
    try {
      if (label && view) {
        el.style.setProperty(
          "--ud-cloud-label",
          view.getComputedStyle(label).color,
        );
      }
      if (icon && view) {
        el.style.setProperty(
          "--ud-cloud-icon",
          view.getComputedStyle(icon).color,
        );
      }
    } finally {
      if (focused) el.classList.add("gpfocus");
    }
  }, [el, labelSel, iconSel, stateKey]);
}

/** The icon and "CLOUD SAVES: <status>" text, in Steam's markup. */
const CloudLineBody: FC<{
  Icon: IconType;
  spin: boolean;
  label: string;
  text: ReactNode;
}> = ({ Icon, spin, label, text }) => {
  const c = getNativeClasses().playBar;
  return (
    <>
      <span className={c.CloudStatusIcon}>
        <Icon className={cx(c.CloudIconSVG, spin && "unifideck-cloud-spin")} />
      </span>
      <span className={c.CloudStatusLabel}>
        {label}: <span>{text}</span>
      </span>
    </>
  );
};

/** Desktop PlayBar 2-line stat block matching Installed Size / Last Played / Played. */
const DesktopCloudStat: FC<{
  line: CloudLine;
  open?: () => void;
  disabled?: boolean;
  labelOverride?: string;
}> = ({ line, open, disabled, labelOverride }) => {
  const { t } = useTranslation();
  const c = getNativeClasses().playBar;
  const Icon = line.busy ? FaSyncAlt : FaCloud;
  const label = labelOverride ?? t("play.cloudSave.label");
  const text = line.token ? steamText(line.token, t(line.key)) : t(line.key);
  const interactive = Boolean(open && !disabled);
  return (
    <div
      className={cx(
        c.GameStat,
        c.LastPlayed,
        line.problem && c.CloudStatusSyncFail,
      )}
      data-se-stat="cloud"
      data-unifideck-cloud-stat=""
      data-unifideck-cloud-problem={line.problem ? "1" : undefined}
      data-unifideck-cloud-busy={line.busy ? "1" : undefined}
      role={interactive ? "button" : undefined}
      tabIndex={interactive ? 0 : undefined}
      onClick={interactive ? open : undefined}
      onKeyDown={
        interactive
          ? (e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                open?.();
              }
            }
          : undefined
      }
      style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        cursor: interactive ? "pointer" : "default",
        marginInlineStart: 20,
      }}
    >
      <span
        className="unifideck-cloud-stat-icon"
        style={{
          display: "inline-flex",
          alignItems: "center",
          opacity: 0.72,
          fontSize: 16,
        }}
      >
        <Icon className={cx(line.busy && "unifideck-cloud-spin")} />
      </span>
      <div className={cx(c.GameStatRight, c.LastPlayedRight)}>
        <div className={cx(c.PlayBarLabel, c.LastPlayedLabel)}>{label}</div>
        <div className={cx(c.PlayBarDetailLabel, c.LastPlayedInfo)}>{text}</div>
      </div>
    </div>
  );
};

/**
 * One line for every store. `open` makes it focusable and selectable (a store
 * we sync); without it the line only reports (Xbox PC, synced by its runtime).
 */
const CloudStatusLine: FC<{
  line: CloudLine;
  open?: () => void;
  disabled?: boolean;
  labelOverride?: string;
  desktopStat?: boolean;
}> = ({ line, open, disabled, labelOverride, desktopStat }) => {
  const { t } = useTranslation();
  const [el, setEl] = useState<HTMLDivElement | null>(null);
  const native = getNativeClasses();
  const c = native.playBar;
  const labelSel = selectorOf(c.CloudStatusLabel);
  const iconSel = selectorOf(c.CloudStatusIcon);
  const appButtonsSel = selectorOf(native.details.AppButtons);
  const actionButtonSel = selectorOf(native.details.ActionButtonAndStatusPanel);
  const cloudRowSel = selectorOf(c.CloudStatusRow);
  const menuBtnSel = selectorOf(c.MenuButton);
  const statusAndStatsSel = selectorOf(c.StatusAndStats);
  useRestingColours(
    desktopStat ? null : el,
    labelSel,
    iconSel,
    `${line.key}|${line.problem ? 1 : 0}|${line.busy ? 1 : 0}`,
  );
  useEffect(() => {
    if (desktopStat || !el) return;
    return observeFloatingCloudRow(el, {
      appButtonsSel,
      actionButtonSel,
      cloudRowSel,
      menuBtnSel,
      statusAndStatsSel,
    });
  }, [
    desktopStat,
    el,
    appButtonsSel,
    actionButtonSel,
    cloudRowSel,
    menuBtnSel,
    statusAndStatsSel,
  ]);
  const handleScrollIntoView = useCallback(
    () => handleFloatingCloudScrollIntoView(el),
    [el],
  );
  if (desktopStat) {
    return (
      <DesktopCloudStat
        line={line}
        open={open}
        disabled={disabled}
        labelOverride={labelOverride}
      />
    );
  }
  const text = line.token ? steamText(line.token, t(line.key)) : t(line.key);
  const body = (
    <CloudLineBody
      Icon={line.busy ? FaSyncAlt : FaCloud}
      spin={line.busy}
      label={labelOverride ?? t("play.cloudSave.label")}
      text={text}
    />
  );
  if (!open) {
    return (
      <div
        ref={setEl}
        className={cx(
          ROW_MARKER,
          c.CloudStatusRow,
          line.problem && c.CloudStatusSyncFail,
        )}
      >
        {body}
      </div>
    );
  }
  const pinned = [
    labelSel &&
      `.${ROW_MARKER}.gpfocus ${labelSel}{color:var(--ud-cloud-label)!important}`,
    iconSel &&
      `.${ROW_MARKER}.gpfocus ${iconSel}{color:var(--ud-cloud-icon)!important}`,
    `.${ROW_MARKER}.gpfocus{background:transparent!important}`,
  ]
    .filter(Boolean)
    .join("");
  return (
    <Focusable
      ref={setEl}
      className={cx(
        ROW_MARKER,
        c.CloudStatusRow,
        line.problem && c.CloudStatusSyncFail,
      )}
      onActivate={disabled ? undefined : open}
      onClick={disabled ? undefined : open}
      noFocusRing={false}
      {...({ fnScrollIntoViewHandler: handleScrollIntoView } as Record<
        string,
        unknown
      >)}
    >
      <style>{pinned}</style>
      {body}
    </Focusable>
  );
};

/** A store we sync: Epic, GOG, EA. */
const SyncedRow: FC<{ game: Game; desktopStat?: boolean }> = ({
  game,
  desktopStat,
}) => {
  const view = useCloudSaveView(game.store, game.id, game.title);
  const line = view.visible ? cloudSaveViewLine(view) : null;
  if (!line) return null;
  return (
    <CloudStatusLine
      line={line}
      open={view.open}
      disabled={view.disabled}
      desktopStat={desktopStat}
    />
  );
};

/** Xbox PC: its runtime syncs inside the game, so the line only reports. */
const RuntimeRow: FC<{ game: Game; desktopStat?: boolean }> = ({
  game,
  desktopStat,
}) => {
  const status = useXboxSaveStatus(game.id);
  const line = status?.applicable ? xboxSaveLine(status.state) : null;
  return line ? (
    <CloudStatusLine line={line} desktopStat={desktopStat} />
  ) : null;
};

export const NativeCloudStatusRow: FC<{
  appId: number;
  desktopStat?: boolean;
}> = ({ appId, desktopStat }) => {
  const { data: game } = useGameInfo(appId);
  if (!game) return null;
  return usesXboxSaveLine(game) ? (
    <RuntimeRow game={game} desktopStat={desktopStat} />
  ) : (
    <SyncedRow game={game} desktopStat={desktopStat} />
  );
};

/** Status row rendered under Steam's PlaySection for tracked native Steam games. */
export const NativeSteamP2pStatusRow: FC<{
  appId: number;
  title?: string;
}> = ({ appId, title }) => {
  const { t } = useTranslation();
  const iroh = useIrohStore();
  const tracked = iroh.active && iroh.trackedSteamIds.has(appId);
  const gameId = String(appId);
  const { data } = useCloudSaveStatus("steam", gameId, {
    forceEnabled: tracked,
  });

  const open = useCallback(() => {
    const resolvedTitle = title || `Steam App ${appId}`;
    showModal(
      <IrohSteamGameModal
        appId={appId}
        gameTitle={resolvedTitle}
        closeModal={() => {}}
      />,
    );
  }, [appId, title]);

  if (!tracked) return null;

  const syncing = !!data?.in_progress;
  const unresolved = !!data && !data.save_path_resolved;
  const cloudAvailable = data?.has_cloud_saves === true;
  const remote = data?.remote_snapshot;
  const hasLocal = !!data?.has_local_saves;
  const hasCloud = cloudAvailable || !!remote;
  const verdict = data?.sync_verdict ?? null;
  const oneSided = hasCloud !== hasLocal;
  const diverged =
    hasCloud &&
    hasLocal &&
    !!data?.local_snapshot?.timestamp &&
    !!remote?.timestamp &&
    Math.abs(data.local_snapshot.timestamp - remote.timestamp) > 2;
  const outOfSync = verdict ? verdict !== "in_sync" : diverged || oneSided;

  const state = !data
    ? "checking"
    : syncing
    ? "syncing"
    : unresolved
    ? "unresolved"
    : data.cloud_check_failed
    ? "check-connection"
    : outOfSync
    ? "out-of-sync"
    : verdict === "in_sync" || (hasCloud && hasLocal)
    ? "in-sync"
    : "empty";

  const line = cloudSaveViewLine({ state, verdict, cloudAvailable });
  if (!line) return null;

  return (
    <CloudStatusLine
      line={line}
      open={open}
      labelOverride={t("irohSync.rowLabel")}
    />
  );
};
