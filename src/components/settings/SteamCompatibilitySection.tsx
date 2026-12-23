import type { FC } from "react";
import { ButtonItem, ConfirmModal, showModal } from "@decky/ui";
import { useTranslation } from "react-i18next";
import { PanelSection, PanelSectionRow } from "../shared/QamSection";
import { UI } from "../../lib/ui-colors";
import { surfaceReports } from "../../lib/steam-bridge/steam-modules/health";

const order = { off: 0, degraded: 1, ok: 2, "not-needed": 3 };
const colors = {
  off: UI.dangerText,
  degraded: UI.amber,
  ok: UI.green,
  "not-needed": UI.subtle,
};

/** Snapshot on open so a newly visited Steam surface appears without reloading the plugin. */
const SteamCompatibilityDialog: FC<{ closeModal?: () => void }> = ({
  closeModal,
}) => {
  const { t } = useTranslation();
  const labels = {
    off: t("steamCompatibility.off", "Unavailable"),
    degraded: t("steamCompatibility.degraded", "Limited"),
    ok: t("steamCompatibility.ok", "Working"),
    "not-needed": t("steamCompatibility.notNeeded", "Not needed"),
  };
  const rows = Object.entries(surfaceReports()).sort(
    ([a, x], [b, y]) => order[x.state] - order[y.state] || a.localeCompare(b),
  );
  return (
    <ConfirmModal
      bAlertDialog
      strTitle={t("steamCompatibility.title", "Steam compatibility")}
      strOKButtonText={t("common.close")}
      onOK={closeModal}
      onCancel={closeModal}
    >
      {!rows.length &&
        t(
          "steamCompatibility.empty",
          "Open the library or a game page to check integrations.",
        )}
      {rows.map(([id, report]) => (
        <div
          key={id}
          style={{
            paddingBlock: 8,
            borderBottom: "1px solid " + UI.fillSoft,
            overflowWrap: "anywhere",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              gap: 12,
            }}
          >
            <span>
              {id.replace(/[-:]/g, " ")} · {report.backend}
            </span>
            <strong style={{ color: colors[report.state] }}>
              {labels[report.state]}
            </strong>
          </div>
          {report.cost && <div>{report.cost}</div>}
          {report.detail && (
            <div style={{ color: UI.subtle }}>{report.detail}</div>
          )}
        </div>
      ))}
    </ConfirmModal>
  );
};

export const SteamCompatibilitySection: FC = () => {
  const { t } = useTranslation();
  return (
    <PanelSection>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          onClick={() => showModal(<SteamCompatibilityDialog />)}
        >
          {t("steamCompatibility.title", "Steam compatibility")}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
};
