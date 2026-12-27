import { describe, expect, it, vi } from "vitest";

vi.mock("@decky/api", () => ({ call: vi.fn() }));
vi.mock("../api/event-bus-client", () => ({ useEventBus: vi.fn() }));

import { matchesPlaytimeEvent } from "./useGamePlaytime";

describe("matchesPlaytimeEvent", () => {
  it("matches events for the active store and game_id", () => {
    expect(
      matchesPlaytimeEvent(
        { store: "dlsite", game_id: "RJ259845", duration_secs: 9414 },
        "dlsite",
        "RJ259845",
      ),
    ).toBe(true);
  });

  it("ignores events for other games or missing identifiers", () => {
    expect(
      matchesPlaytimeEvent({ store: "gog", game_id: "1549831584" }, "dlsite", "RJ259845"),
    ).toBe(false);
    expect(matchesPlaytimeEvent({ store: "dlsite", game_id: "RJ259845" }, null, "RJ259845")).toBe(
      false,
    );
    expect(
      matchesPlaytimeEvent({ store: "dlsite", game_id: "RJ259845" }, "dlsite", undefined),
    ).toBe(false);
  });
});
