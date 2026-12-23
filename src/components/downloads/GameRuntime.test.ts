// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import type { Game } from "../../types/api";
import { launchPlatform, matchesPlatform, watchRuntimeLicenses } from "./GameRuntime";
import { showModal } from "@decky/ui";
import { call } from "@decky/api";
import type { DownloadSnapshot } from "../../stores/download-store";

vi.mock("@decky/ui", () => ({ showModal: vi.fn() }));
vi.mock("@decky/api", () => ({ call: vi.fn().mockResolvedValue(true) }));

describe("runtime selection", () => {
  it("distinguishes macOS bundles, Wine, Proton and unknown files", () => {
    const game = { exe_path: "/game/Title.exe" } as Game;
    expect(launchPlatform(game, "MacIntel")).toBe("wine");
    expect(launchPlatform(game, "Linux x86_64")).toBe("proton");
    expect(matchesPlatform({ exe_path: "Example.app/Contents/MacOS/Example" } as Game, "mac")).toBe(
      true,
    );
    expect(matchesPlatform({} as Game, "unknown")).toBe(true);
  });
  it.each(["VX Ace", "Winetricks: d3dx9_43, dotnet48, vcrun2022"])(
    "prompts once for %s and sends the user's decision",
    (edition) => {
      vi.clearAllMocks();
      const queue = {
        active: [
          {
            store: "dlsite",
            game_id: "RJ259845",
            download_phase: "preparing",
            phase_message: "rtp-license:" + edition,
          },
        ],
      };
      const stop = watchRuntimeLicenses({
        getSnapshot: () => ({ queue } as DownloadSnapshot),
        subscribe: (fn) => {
          fn();
          return () => {};
        },
      });
      expect(showModal).toHaveBeenCalledTimes(1);
      expect(call).not.toHaveBeenCalled();
      const dialog = vi.mocked(showModal).mock.calls[0][0] as {
        props: { decide: (ok: boolean) => void };
      };
      dialog.props.decide(false);
      expect(call).toHaveBeenCalledWith(
        "respond_runtime_license",
        "dlsite",
        "RJ259845",
        edition,
        false,
      );
      stop();
    },
  );
});
