import { createInstance } from "i18next";
import { expect, it } from "vitest";
import english from "../../i18n/locales/en-US.json";
import { ours } from "../../lib/steam-bridge/steam-downloads/test-helpers";
import { describeDownload } from "./download-progress-text";

it("shows adaptive progress and recovery in the Decky row and play bar", async () => {
  const i18n = createInstance();
  await i18n.init({ lng: "en", resources: { en: { translation: english } } });
  const item = ours("42", {
    store: "dmm",
    status: "running",
    progress_percent: 42,
    downloaded_bytes: 42 * 1024 ** 2,
    total_bytes: 100 * 1024 ** 2,
    speed_mbps: 2,
    eta_seconds: 29,
    phase_message: "adaptive:2",
  });
  const t = i18n.getFixedT("en");
  expect(describeDownload(item, t)).toMatchObject({
    label: "Adaptive download · Connections 2",
    pct: 42,
    indeterminate: false,
    rate: "2.0 MB/s · ETA: 00:29",
  });
  item.phase_message = "reconnecting";
  expect(describeDownload(item, t)).toMatchObject({
    label: "Reconnecting…",
    pct: 42,
    rate: null,
  });
  item.download_phase = "extracting";
  expect(describeDownload(item, t).label).not.toBe("Reconnecting…");
});
