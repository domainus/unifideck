/**
 * DesktopGameInfoSection: rich Game Info card for Desktop Steam (Millennium).
 *
 * Replaces Desktop Steam's hardcoded "Some detailed information on <Game> is
 * unavailable because it is a non-Steam game or mod" banner directly beneath
 * the Play Bar using Steam's native `AppDetailsSection` container and
 * Unifideck's on-demand `useGameMetadata` payload (including DLsite, JAST USA,
 * FANZA/DMM, GOG, Epic, Amazon, Ubisoft, itch.io, and Steam-matched metadata).
 */
import { FC, ReactNode } from "react";
import { showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";
import { useGameInfo } from "../../hooks/useGameInfo";
import { useGameMetadata } from "../../hooks/useGameMetadata";
import { useDlcLink } from "../../hooks/useDlcLink";
import {
  getAppDetailsSection,
  steamText,
} from "../../lib/steam-bridge/native-app-details";
import { StoreIcon } from "../../components/shared/StoreIcon";
import {
  activateLink,
  gameLinks,
} from "../../components/info/GameInfoNavButtons";
import { asCategory, CompatBadge } from "../../components/info/CompatBadge";
import { GameInfoDetailsModal } from "../../components/info/GameInfoDetailsModal";
import { STORE_VISUALS } from "../../types/store";
import { metacriticColor, UI } from "../../lib/ui-colors";
import type { Game, GameMetadata } from "../../types/api";

interface Props {
  appId: number;
  overview: object;
  fallback: () => ReactNode;
}

const DESKTOP_INFO_CSS = `
.unifideck-desktop-info {
  display: flex;
  flex-direction: column;
  gap: var(--se-space-3, 14px);
  padding: var(--se-space-4, 16px) var(--se-space-5, 20px);
  border-radius: var(--se-radius-lg, 6px);
  background: var(--se-glass-bar, var(--se-surface, rgba(255, 255, 255, 0.04)));
  -webkit-backdrop-filter: var(--se-blur-bar, none);
  backdrop-filter: var(--se-blur-bar, none);
  box-shadow: var(--se-edge, inset 0 0 0 1px var(--se-hairline, rgba(255, 255, 255, 0.07)));
  font-family: var(--se-font, inherit);
  color: var(--se-text, rgba(255, 255, 255, 0.88));
  font-size: var(--se-fs-md, 13px);
  line-height: 1.5;
}
.unifideck-desktop-info-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--se-space-2, 10px);
}
.unifideck-desktop-info-store {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: var(--se-radius-sm, 4px);
  background: var(--se-surface-2, rgba(255, 255, 255, 0.08));
  box-shadow: inset 0 0 0 1px var(--se-hairline, rgba(255, 255, 255, 0.08));
  font-weight: 600;
  font-size: var(--se-fs-sm, 12px);
  color: var(--se-text-strong, rgba(255, 255, 255, 0.92));
}
.unifideck-desktop-info-desc {
  margin: 0;
  font-size: var(--se-fs-lg, 14px);
  line-height: 1.55;
  color: var(--se-text, rgba(255, 255, 255, 0.84));
  white-space: pre-line;
}
.unifideck-desktop-info-facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--se-space-3, 12px) var(--se-space-6, 28px);
  min-width: 0;
}
.unifideck-desktop-info-fact {
  display: flex;
  flex-direction: column;
  gap: var(--se-space-1, 3px);
  min-width: 0;
}
.unifideck-desktop-info-label {
  font: var(--se-label-font, 600 11px/1.2 inherit);
  letter-spacing: var(--se-label-spacing, 0.05em);
  text-transform: uppercase;
  color: var(--se-label-color, var(--se-text-faint, rgba(255, 255, 255, 0.52)));
}
.unifideck-desktop-info-value {
  font: 600 var(--se-fs-md, 13px)/1.35 var(--se-font, inherit);
  color: var(--se-text-strong, rgba(255, 255, 255, 0.9));
  word-break: break-word;
}
.unifideck-desktop-info-genres {
  display: flex;
  flex-wrap: wrap;
  gap: var(--se-space-2, 6px);
}
.unifideck-desktop-info-tag {
  padding: 3px 9px;
  border-radius: var(--se-radius-sm, 4px);
  background: var(--se-surface-2, rgba(255, 255, 255, 0.07));
  box-shadow: inset 0 0 0 1px var(--se-hairline, rgba(255, 255, 255, 0.06));
  color: var(--se-text-muted, rgba(255, 255, 255, 0.82));
  font-size: var(--se-fs-sm, 12px);
  font-weight: 500;
}
.unifideck-desktop-info-links {
  display: flex;
  flex-wrap: wrap;
  gap: var(--se-space-2, 8px);
  padding-top: var(--se-space-1, 4px);
}
.unifideck-desktop-info-link {
  display: inline-flex;
  align-items: center;
  height: var(--se-btn-h, 30px);
  padding: var(--se-btn-pad, 0 12px);
  border: 0;
  border-radius: var(--se-radius-control, var(--se-radius-sm, 6px));
  background: var(--se-btn-bg, var(--se-surface-2, rgba(255, 255, 255, 0.08)));
  box-shadow: var(--se-btn-edge, inset 0 0 0 1px var(--se-hairline, rgba(255, 255, 255, 0.08)));
  color: var(--se-btn-color, var(--se-text, rgba(255, 255, 255, 0.88)));
  font: var(--se-btn-font, 600 12px/1 inherit);
  cursor: pointer;
  transition: background var(--se-dur, 140ms) var(--se-ease, ease), color var(--se-dur, 140ms) var(--se-ease, ease);
}
.unifideck-desktop-info-link:hover,
.unifideck-desktop-info-link:focus-visible {
  background: var(--se-btn-bg-hover, var(--se-hover, rgba(255, 255, 255, 0.16)));
  color: var(--se-text-strong, #ffffff);
  outline: none;
}
`;

const Fact: FC<{ label: string; children: ReactNode }> = ({
  label,
  children,
}) => (
  <div className="unifideck-desktop-info-fact">
    <div className="unifideck-desktop-info-label">{label}</div>
    <div className="unifideck-desktop-info-value">{children}</div>
  </div>
);

const DesktopInfoBody: FC<{
  game: Game;
  meta: GameMetadata;
  dlcAction?: () => void;
}> = ({ game, meta, dlcAction }) => {
  const { t } = useTranslation();
  const storeName = STORE_VISUALS[game.store]?.display_name ?? game.store;
  const links = gameLinks(meta, dlcAction);
  const track = meta.compat_device;
  const category = asCategory(meta.compat?.[track]?.category);
  const showCompat = category > 0;

  return (
    <div className="unifideck-desktop-info" data-unifideck-desktop-info="">
      <style>{DESKTOP_INFO_CSS}</style>
      <div className="unifideck-desktop-info-header">
        <span className="unifideck-desktop-info-store">
          <StoreIcon store={game.store} size={14} />
          {storeName}
        </span>
        {meta.fanza_rating && (
          <span>
            ★ {meta.fanza_rating.stars.toLocaleString()} / 5 (
            {meta.fanza_rating.count.toLocaleString()})
          </span>
        )}
        {meta.metacritic != null && (
          <span
            style={{
              padding: "2px 7px",
              borderRadius: 3,
              background: metacriticColor(meta.metacritic),
              color: "#000000",
              fontWeight: 700,
              fontSize: 12,
            }}
          >
            {meta.metacritic}
          </span>
        )}
        {showCompat && (
          <button
            type="button"
            className="unifideck-desktop-info-link"
            style={{ padding: "3px 8px" }}
            onClick={() =>
              showModal(
                <GameInfoDetailsModal meta={meta} closeModal={() => {}} />,
              )
            }
          >
            <CompatBadge category={category} track={track} />
          </button>
        )}
      </div>

      {meta.description && (
        <p className="unifideck-desktop-info-desc">{meta.description}</p>
      )}

      <div className="unifideck-desktop-info-facts">
        {meta.original_title && meta.original_title !== game.title && (
          <Fact label={t("gameInfoPanel.labels.originalTitle")}>
            {meta.original_title}
          </Fact>
        )}
        {meta.developer && (
          <Fact label={t("gameInfoPanel.labels.developer")}>
            {meta.developer}
          </Fact>
        )}
        {meta.publisher && (
          <Fact label={t("gameInfoPanel.labels.publisher")}>
            {meta.publisher}
          </Fact>
        )}
        {meta.release_date && (
          <Fact label={t("gameInfoPanel.labels.released")}>
            {meta.release_date}
          </Fact>
        )}
      </div>

      {meta.genres.length > 0 && (
        <div className="unifideck-desktop-info-genres">
          {meta.genres.slice(0, 8).map((genre) => (
            <span key={genre} className="unifideck-desktop-info-tag">
              {genre}
            </span>
          ))}
        </div>
      )}

      {links.length > 0 && (
        <div className="unifideck-desktop-info-links">
          {links.map((link) => (
            <button
              key={link.key}
              type="button"
              className="unifideck-desktop-info-link"
              onClick={() => activateLink(link)}
            >
              {t(`gameInfoPanel.buttons.${link.labelKey}`)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
};

export const DesktopGameInfoSection: FC<Props> = ({ appId, fallback }) => {
  const { t } = useTranslation();
  const { data: game } = useGameInfo(appId);
  const {
    data: meta,
    loading: metaLoading,
    error: metaError,
    refresh: refreshMeta,
  } = useGameMetadata(appId);
  const dlcAction = useDlcLink(game);

  if (!game) return <>{fallback()}</>;

  const Section = getAppDetailsSection();
  const sectionLabel = steamText(
    "#AppDetails_Tab_GameInfo",
    t("gameInfoPanel.buttons.details"),
  );

  const inner = meta ? (
    <DesktopInfoBody game={game} meta={meta} dlcAction={dlcAction} />
  ) : (
    <div className="unifideck-desktop-info" data-unifideck-desktop-info="">
      <style>{DESKTOP_INFO_CSS}</style>
      <div className="unifideck-desktop-info-header">
        <span style={{ color: UI.muted }}>
          {metaError
            ? t("gameInfoPanel.failedToLoadMetadata")
            : metaLoading
            ? t("gameInfoPanel.loading")
            : t("gameInfoPanel.noMetadata")}
        </span>
        {metaError && (
          <button
            type="button"
            className="unifideck-desktop-info-link"
            onClick={() => void refreshMeta()}
          >
            {t("common.retry")}
          </button>
        )}
      </div>
    </div>
  );

  if (!Section) return inner;

  return (
    <Section label={sectionLabel} availableOffline>
      {inner}
    </Section>
  );
};
