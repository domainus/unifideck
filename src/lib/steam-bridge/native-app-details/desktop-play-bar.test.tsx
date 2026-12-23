// @vitest-environment jsdom
import { expect, it } from "vitest";
import { hideDesktopStats } from "./desktop-play-bar";

it("restores the original stats and leaves unknown controls visible", () => {
  const row = document.createElement("div");
  const end = document.createElement("span");
  const stats = document.createElement("div");
  const wrapper = document.createElement("div");
  wrapper.append(end);
  row.append(wrapper, stats);
  stats.style.display = "flex";
  hideDesktopStats(end, "stats");
  expect(stats.style.display).toBe("flex");
  stats.className = "stats";
  const restore = hideDesktopStats(end, "stats");
  expect(stats.style.display).toBe("none");
  restore?.();
  expect(stats.style.display).toBe("flex");
});

it("recognizes desktop stats by component props without matching the parent bar", () => {
  const row = document.createElement("div");
  const end = document.createElement("span");
  const stats = document.createElement("div");
  row.append(end, stats);
  const bar = { stateNode: row, memoizedProps: { onSeek: undefined } };
  Object.assign(stats, { __reactFiber$x: { return: bar } });
  hideDesktopStats(end);
  expect(stats.style.display).toBe("");
  Object.assign(stats, {
    __reactFiber$x: { return: { memoizedProps: { onSeek: undefined }, return: bar } },
  });
  hideDesktopStats(end);
  expect(stats.style.display).toBe("none");
});
