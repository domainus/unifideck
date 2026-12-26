/**
 * NativeAppButtons: our extra icon button in Steam's `AppButtons` row.
 *
 * Steam's own controller and gear buttons stay as they are. After them
 * comes Uninstall (trash), for an installed game, so it is one press away
 * as it was in our old play row; the gear menu offers it too. It sits in
 * Steam's `MenuButtonContainer`, so it takes the same spacing and theme
 * rules as the buttons beside it. Cloud saves have their own status line
 * under the play bar (`NativeCloudStatusRow`).
 */
import { FC } from "react";
import { DialogButton } from "@decky/ui";
import { useTranslation } from "react-i18next";
import { FaTrash } from "react-icons/fa";
import { DownloadProvider } from "../../contexts/DownloadContext";
import { usePlayActions } from "../../hooks/usePlayActions";
import { usePlaySection } from "../../hooks/usePlaySection";
import { getNativeClasses } from "../../lib/steam-bridge/native-app-details";
import { iconBtnClass, iconBtnStyle } from "../../components/play/PlayMeta";
import { PLAY_FOCUS_CSS } from "../../components/play/play.css";

const DESKTOP_UNINSTALL_CSS = `
.unifideck-desktop-uninstall {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  width: 40px;
  height: 40px;
  min-width: 40px;
  padding: 0;
  margin: 0;
  border: 0;
  border-radius: var(--se-radius-md, 6px);
  background: transparent;
  color: var(--se-text-muted, rgba(255, 255, 255, 0.65));
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease, transform 120ms ease;
}
.unifideck-desktop-uninstall:hover:not(:disabled),
.unifideck-desktop-uninstall:focus-visible:not(:disabled) {
  background: var(--se-danger-surface, rgba(229, 72, 77, 0.14));
  color: var(--se-danger, #e5484d);
  outline: none;
}
.unifideck-desktop-uninstall:active:not(:disabled) {
  transform: scale(0.95);
}
.unifideck-desktop-uninstall:disabled {
  opacity: 0.4;
  cursor: default;
}
.unifideck-desktop-uninstall svg {
  width: 18px;
  height: 18px;
  flex: none;
}
`;

const DesktopTrashGlyph: FC = () => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.75"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <path d="M4 7h16" />
    <path d="M9.5 7V4.5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1V7" />
    <path d="M6.5 7l1 12.5a1.5 1.5 0 0 0 1.5 1.5h6a1.5 1.5 0 0 0 1.5-1.5l1-12.5" />
    <path d="M10 11.5v5M14 11.5v5" />
  </svg>
);

const UninstallButton: FC<{ appId: number; desktop?: boolean }> = ({
  appId,
  desktop,
}) => {
  const { t } = useTranslation();
  const state = usePlaySection(appId);
  const actions = usePlayActions(appId);
  const installed =
    state.kind === "installed" ||
    (state.kind === "pc-unsupported" && state.installed);
  if (!installed) return null;
  if (desktop) {
    return (
      <div
        className={getNativeClasses().playBar.MenuButtonContainer}
        data-unifideck-uninstall="desktop"
        style={{
          display: "inline-flex",
          alignItems: "center",
          marginInlineStart: 20,
        }}
      >
        <style>{DESKTOP_UNINSTALL_CSS}</style>
        <button
          type="button"
          className="unifideck-desktop-uninstall"
          disabled={actions.isWorking}
          onClick={actions.uninstall}
          title={t("play.uninstall")}
          aria-label={t("play.uninstall")}
        >
          <DesktopTrashGlyph />
        </button>
      </div>
    );
  }
  return (
    <div
      className={getNativeClasses().playBar.MenuButtonContainer}
      data-unifideck-uninstall=""
    >
      {/* Our icon-button rules (padding 0, 24 px glyph, focus states):
          without them Steam's DialogButton padding squeezes the glyph to
          0 px wide. Scoped to `unifideck-*`, inline so they land in this
          document. */}
      <style>{PLAY_FOCUS_CSS}</style>
      <DialogButton
        className={iconBtnClass()}
        style={iconBtnStyle}
        disabled={actions.isWorking}
        onClick={actions.uninstall}
        aria-label={t("play.uninstall")}
      >
        <FaTrash />
      </DialogButton>
    </div>
  );
};

export const NativeAppButtons: FC<{ appId: number; desktop?: boolean }> = ({
  appId,
  desktop,
}) => (
  <DownloadProvider>
    <UninstallButton appId={appId} desktop={desktop} />
  </DownloadProvider>
);
