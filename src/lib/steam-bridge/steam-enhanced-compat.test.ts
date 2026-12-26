// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const getUnifideckGameMock = vi.fn();
const navigateToAppMock = vi.fn();

vi.mock("../library-filters", () => ({
  getUnifideckGame: (...args: unknown[]) => getUnifideckGameMock(...args),
  UNIFIDECK_CACHE_UPDATED_EVENT: "unifideck-cache-updated",
}));

vi.mock("./navigate-to-app", () => ({
  navigateToApp: (...args: unknown[]) => navigateToAppMock(...args),
}));

import {
  handleSteamEnhancedClick,
  reconcileCoverChip,
  STEAM_ENHANCED_COMPAT_CSS,
  syncEasyGridMenuItems,
  syncPlayButtonInstallIcon,
} from "./steam-enhanced-compat";

function attachFiber(el: Element, appid: number): void {
  (el as unknown as Record<string, unknown>).__reactFiber$test = {
    memoizedProps: { app: { appid } },
  };
}

describe("steam-enhanced-compat", () => {
  beforeEach(() => {
    getUnifideckGameMock.mockReset();
    navigateToAppMock.mockReset();
    document.body.innerHTML = "";
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("flips .se-cover-chip from ready to install for uninstalled Unifideck shortcuts", () => {
    const tile = document.createElement("div");
    attachFiber(tile, 3_000_000_042);
    const chip = document.createElement("span");
    chip.className = "se-cover-chip";
    chip.setAttribute("data-state", "ready");
    chip.setAttribute("data-se-tip", "Play");
    tile.appendChild(chip);
    document.body.appendChild(tile);

    getUnifideckGameMock.mockReturnValue({
      store: "gog",
      storeGameId: "123",
      isInstalled: false,
    });

    expect(reconcileCoverChip(chip)).toBe(3_000_000_042);
    expect(chip.getAttribute("data-state")).toBe("install");
    expect(chip.getAttribute("data-se-tip")).toBe("Install");
    expect(chip.getAttribute("data-unifideck-uninstalled")).toBe("1");
  });

  it("leaves .se-cover-chip ready for installed Unifideck games and native Steam games", () => {
    const tile = document.createElement("div");
    attachFiber(tile, 3_000_000_099);
    const chip = document.createElement("span");
    chip.className = "se-cover-chip";
    chip.setAttribute("data-state", "ready");
    tile.appendChild(chip);

    getUnifideckGameMock.mockReturnValue({
      store: "epic",
      storeGameId: "abc",
      isInstalled: true,
    });
    expect(reconcileCoverChip(chip)).toBeNull();
    expect(chip.getAttribute("data-state")).toBe("ready");

    getUnifideckGameMock.mockReturnValue(null);
    expect(reconcileCoverChip(chip)).toBeNull();
    expect(chip.getAttribute("data-state")).toBe("ready");
  });

  it("intercepts clicks on uninstalled Unifideck .se-cover-chip and navigates to the game page", () => {
    const tile = document.createElement("div");
    attachFiber(tile, 3_000_000_777);
    const chip = document.createElement("span");
    chip.className = "se-cover-chip";
    chip.setAttribute("data-state", "install");
    tile.appendChild(chip);
    document.body.appendChild(tile);

    getUnifideckGameMock.mockReturnValue({
      store: "dlsite",
      storeGameId: "RJ123",
      isInstalled: false,
    });

    const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
    Object.defineProperty(ev, "target", { value: chip });
    expect(handleSteamEnhancedClick(ev)).toBe(true);
    expect(ev.defaultPrevented).toBe(true);
    expect(navigateToAppMock).toHaveBeenCalledWith(3_000_000_777);
  });

  it("lets clicks on installed Unifideck .se-cover-chip pass through to Steam-Enhanced runGame", () => {
    const tile = document.createElement("div");
    attachFiber(tile, 3_000_000_888);
    const chip = document.createElement("span");
    chip.className = "se-cover-chip";
    chip.setAttribute("data-state", "ready");
    tile.appendChild(chip);
    document.body.appendChild(tile);

    getUnifideckGameMock.mockReturnValue({
      store: "gog",
      storeGameId: "555",
      isInstalled: true,
    });

    const ev = new MouseEvent("click", { bubbles: true, cancelable: true });
    Object.defineProperty(ev, "target", { value: chip });
    expect(handleSteamEnhancedClick(ev)).toBe(false);
    expect(ev.defaultPrevented).toBe(false);
    expect(navigateToAppMock).not.toHaveBeenCalled();
  });

  it("corrects Steam-Enhanced game-page PlayButton icon from refresh to install for uninstalled shortcuts", () => {
    const container = document.createElement("div");
    attachFiber(container, 3_000_000_321);
    container.setAttribute("data-se-pb-tone", "install");
    container.setAttribute("data-se-pb-icon", "refresh");

    getUnifideckGameMock.mockReturnValue({
      store: "jastusa",
      storeGameId: "99",
      isInstalled: false,
    });

    syncPlayButtonInstallIcon(container);
    expect(container.getAttribute("data-se-pb-icon")).toBe("install");
  });

  it("maps Unifideck context menu items to Steam-Enhanced native duotone icons", () => {
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain(".unifideck-se-menu-exe");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-console");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain(".unifideck-se-menu-cloud");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-cloud");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain(".unifideck-se-menu-p2p");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-lan");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain(".unifideck-se-menu-uninstall");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-trash");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("var(--se-danger)");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("[data-unifideck-easygrid]");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain(".title-area.OSX");
  });

  it("tags Easy SteamGrid submenu rows for Steam-Enhanced 1.9.7 icon & subtitle restoration", () => {
    const menu = document.createElement("div");
    menu.setAttribute("data-se-lib-menu", "game");

    const easyGridRow = document.createElement("div");
    easyGridRow.setAttribute("data-se-gm", "sub");
    easyGridRow.textContent = "Easy SteamGrid";
    menu.appendChild(easyGridRow);

    const otherRow = document.createElement("div");
    otherRow.setAttribute("data-se-gm", "sub");
    otherRow.textContent = "Manage";
    menu.appendChild(otherRow);

    document.body.appendChild(menu);

    syncEasyGridMenuItems(document);

    expect(easyGridRow.hasAttribute("data-unifideck-easygrid")).toBe(true);
    expect(easyGridRow.getAttribute("data-se-gm-hint")).toBe("Browse and replace artwork");
    expect(otherRow.hasAttribute("data-unifideck-easygrid")).toBe(false);
    expect(otherRow.hasAttribute("data-se-gm-hint")).toBe(false);
  });

  it("forwards clicks on Steam-Enhanced Downloads Completed Play icon/wrapper to the inner clickable button", () => {
    const outer = document.createElement("div");
    outer.className = "jikz7sYbM-k-";
    outer.setAttribute("data-se-dl-action", "play");

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "se-dl-icon");
    outer.appendChild(svg);

    const inner = document.createElement("div");
    const onClick = vi.fn();
    (inner as unknown as Record<string, unknown>).__reactProps$test = {
      onClick,
    };
    const clickSpy = vi.spyOn(inner, "click");
    const label = document.createElement("span");
    label.textContent = "Play";
    inner.appendChild(label);
    outer.appendChild(inner);
    document.body.appendChild(outer);

    // Clicking the prepended Play SVG icon forwards to inner.click()
    const iconClick = new MouseEvent("click", {
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(iconClick, "target", { value: svg });
    expect(handleSteamEnhancedClick(iconClick)).toBe(true);
    expect(iconClick.defaultPrevented).toBe(true);
    expect(clickSpy).toHaveBeenCalledTimes(1);

    // Clicking the outer wrapper padding forwards to inner.click()
    const padClick = new MouseEvent("click", {
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(padClick, "target", { value: outer });
    expect(handleSteamEnhancedClick(padClick)).toBe(true);
    expect(clickSpy).toHaveBeenCalledTimes(2);

    // Clicking the inner text directly passes straight through (no double click)
    const textClick = new MouseEvent("click", {
      bubbles: true,
      cancelable: true,
    });
    Object.defineProperty(textClick, "target", { value: label });
    expect(handleSteamEnhancedClick(textClick)).toBe(false);
    expect(textClick.defaultPrevented).toBe(false);
    expect(clickSpy).toHaveBeenCalledTimes(2);
  });

  it("maps distinct Steam-Enhanced play-bar icons and Desktop Game Info card styling", () => {
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain('[data-unifideck-stat="size"]');
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain('[data-unifideck-stat="space"]');
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-drive-download");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain('[data-unifideck-stat="last"]');
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-calendar");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain('[data-unifideck-stat="play"]');
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("--se-icon-hourglass");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("[data-unifideck-cloud-stat]");
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain('[data-unifideck-uninstall="desktop"]');
    expect(STEAM_ENHANCED_COMPAT_CSS).toContain("[data-unifideck-desktop-info]");
  });
});
