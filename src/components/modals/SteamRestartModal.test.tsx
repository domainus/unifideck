/**
 * Regression test for SteamRestartModal: clicking "Restart Now" must call
 * `SteamClient.User.StartRestart(false)` so Desktop Steam (Bazzite/macOS/Linux)
 * actually relaunches instead of exiting via `StartShutdown(false)`.
 */
import { describe, expect, it, vi, afterEach } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock("@decky/ui", () => ({
  ConfirmModal: () => null,
}));

import { SteamRestartModal } from "./SteamRestartModal";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SteamRestartModal", () => {
  it.each([true, false])("waits for Mac restart preparation (ready=%s)", async (ready) => {
    const shutdown = vi.fn();
    const restart = vi.fn();
    const prepare = vi.fn().mockResolvedValue(ready);
    vi.stubGlobal("window", {
      __UNIFIDECK_PREPARE_STEAM_RESTART__: prepare,
      SteamClient: { User: { StartRestart: restart, StartShutdown: shutdown } },
    });
    const el = SteamRestartModal({ reason: "sync" }) as {
      props: { onOK: () => Promise<void> };
    };
    const done = el.props.onOK();
    expect(shutdown).not.toHaveBeenCalled();
    await done;
    expect(prepare).toHaveBeenCalledOnce();
    expect(shutdown).toHaveBeenCalledTimes(ready ? 1 : 0);
    expect(restart).not.toHaveBeenCalled();
  });

  it("calls SteamClient.User.StartRestart(false) when available instead of StartShutdown", () => {
    const startRestart = vi.fn();
    const startShutdown = vi.fn();
    const closeModal = vi.fn();
    vi.stubGlobal("window", {
      SteamClient: {
        User: { StartRestart: startRestart, StartShutdown: startShutdown },
      },
    });

    const el = SteamRestartModal({ reason: "sync", closeModal }) as {
      props: { onOK: () => void };
    };
    el.props.onOK();

    expect(startRestart).toHaveBeenCalledWith(false);
    expect(startShutdown).not.toHaveBeenCalled();
    expect(closeModal).toHaveBeenCalledTimes(1);
  });

  it("falls back to StartShutdown(false) only when StartRestart is absent", () => {
    const startShutdown = vi.fn();
    vi.stubGlobal("window", {
      SteamClient: {
        User: { StartShutdown: startShutdown },
      },
    });

    const el = SteamRestartModal({ reason: "sync" }) as {
      props: { onOK: () => void };
    };
    el.props.onOK();

    expect(startShutdown).toHaveBeenCalledWith(false);
  });
});
