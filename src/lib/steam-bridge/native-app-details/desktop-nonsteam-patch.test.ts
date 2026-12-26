import { afterEach, describe, expect, it, vi } from "vitest";

// The ownership gate reaches @decky/api, which only exists inside Steam.
vi.mock("./gate", () => ({
  isUnifideckAppId: (id: unknown): id is number => id === 2_500_000_001,
}));

import { findNonSteamNotice, patchDesktopNonSteamNotice } from "./desktop-nonsteam-patch";
import * as steamModules from "../steam-modules";

class FakeNonSteamNotice {
  props: { overview?: { appid: number; display_name?: string } };
  constructor(props: { overview?: { appid: number; display_name?: string } }) {
    this.props = props;
  }
  render() {
    // "#AppDetails_Shortcut_Explanation" availableOffline
    return `stock:${this.props.overview?.appid ?? "none"}`;
  }
}
(FakeNonSteamNotice.prototype as unknown as { isReactComponent: object }).isReactComponent = {};

describe("desktop-nonsteam-patch", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("finds and patches the Desktop non-Steam explanation component for Unifideck shortcuts only", () => {
    vi.spyOn(steamModules, "getBackend").mockReturnValue("vite");
    vi.spyOn(steamModules.viteModules, "findBySource").mockReturnValue([
      {
        value: FakeNonSteamNotice,
        name: "hpr",
        unit: "chunk~5ad53110ba.js",
      },
    ]);

    expect(findNonSteamNotice()).toBe(FakeNonSteamNotice);

    const dispose = patchDesktopNonSteamNotice((appId, _overview, fallback) => {
      return `unifideck:${appId}(${String(fallback())})`;
    });
    expect(dispose).not.toBeNull();

    const ours = new FakeNonSteamNotice({
      overview: { appid: 2_500_000_001, display_name: "Red Hood's Woods" },
    });
    expect(ours.render()).toBe("unifideck:2500000001(stock:2500000001)");

    const foreign = new FakeNonSteamNotice({
      overview: { appid: 2_999_999_999, display_name: "Firefox" },
    });
    expect(foreign.render()).toBe("stock:2999999999");

    dispose?.();
    expect(ours.render()).toBe("stock:2500000001");
  });
});
