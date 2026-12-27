import { FC, useEffect, useMemo, useRef, useState } from "react";
import { Dropdown, showModal } from "@decky/ui";
import { call } from "@decky/api";
import { useTranslation } from "react-i18next";
import { PanelSectionRow } from "../shared/QamSection";
import { rpcRoutes } from "../../api/rpc-routes";
import { unwrapRpcEnvelope } from "../../api/useRPC";
import { loadUnifideckCache } from "../../lib/library-filters";
import { syncShortcutDisplayNames } from "../../lib/steam-bridge/overview-enrichment";
import { markShortcutsPendingRestart } from "../../lib/steam-bridge/shortcut-icon-sync";
import { SteamRestartModal } from "../modals/SteamRestartModal";
import { TEXT_MIN, UI } from "../../lib/ui-colors";

interface TitleLangResp {
  language?: string;
  updated_count?: number;
  renamed_count?: number;
}

export const TitleLanguageRow: FC = () => {
  const { t } = useTranslation();
  const [language, setLanguage] = useState<string>("en");
  const [busy, setBusy] = useState<boolean>(false);
  const [renamedCount, setRenamedCount] = useState<number>(0);
  const userTouchedRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const raw = await call<[], unknown>(
          rpcRoutes.getTitleLanguagePreference,
        );
        const res = unwrapRpcEnvelope<TitleLangResp>(raw, {
          route: rpcRoutes.getTitleLanguagePreference,
          throwing: false,
        });
        if (!cancelled && !userTouchedRef.current && res?.language) {
          setLanguage(res.language);
        }
      } catch {
        // Keep default ("en") when backend is still starting.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const options = useMemo(
    () => [
      { data: "en", label: t("librarySync.titleLanguageEnglish") },
      { data: "original", label: t("librarySync.titleLanguageOriginal") },
    ],
    [t],
  );

  const onSelect = async (next: string): Promise<void> => {
    userTouchedRef.current = true;
    setLanguage(next);
    setBusy(true);
    try {
      const raw = await call<[string], unknown>(
        rpcRoutes.setTitleLanguagePreference,
        next,
      );
      const res = unwrapRpcEnvelope<TitleLangResp>(raw, {
        route: rpcRoutes.setTitleLanguagePreference,
        throwing: false,
      });
      const renamed = Number(res?.renamed_count ?? 0);
      await loadUnifideckCache();
      const liveRenamed = syncShortcutDisplayNames(true);
      if (renamed > 0 && liveRenamed < renamed) {
        setRenamedCount(renamed);
        markShortcutsPendingRestart();
        showModal(<SteamRestartModal reason="sync" />);
      } else {
        setRenamedCount(0);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <PanelSectionRow>
        <div style={{ fontSize: TEXT_MIN, opacity: 0.85, marginBottom: 4 }}>
          {t("librarySync.titleLanguage")}
        </div>
        <Dropdown
          rgOptions={options}
          selectedOption={language}
          disabled={busy}
          onChange={(opt) => void onSelect(String(opt.data))}
        />
      </PanelSectionRow>
      {renamedCount > 0 && (
        <PanelSectionRow>
          <div
            role="status"
            style={{ fontSize: TEXT_MIN, color: UI.blue, lineHeight: 1.35 }}
          >
            {t("librarySync.titleLanguageUpdated", { count: renamedCount })}
          </div>
        </PanelSectionRow>
      )}
    </>
  );
};
