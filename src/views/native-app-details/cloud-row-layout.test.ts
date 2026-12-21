import { describe, expect, it } from "vitest";
import { adjustFloatingCloudRowPosition } from "./cloud-row-layout";

interface RectSpec {
  left: number;
  top: number;
  width: number;
  height: number;
}

function makeRect({ left, top, width, height }: RectSpec): DOMRect {
  return {
    x: left,
    y: top,
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  } as DOMRect;
}

function makeNode(
  rect: RectSpec,
  styleProps: Record<string, string> = {},
  childrenMap: Record<string, unknown[]> = {},
) {
  const inline = new Map<string, { value: string; priority: string }>();
  return {
    inline,
    style: {
      setProperty(name: string, value: string, priority = "") {
        inline.set(name, { value, priority });
      },
      removeProperty(name: string) {
        inline.delete(name);
      },
    },
    getBoundingClientRect: () => makeRect(rect),
    querySelector: (sel: string) => childrenMap[sel]?.[0] ?? null,
    querySelectorAll: (sel: string) => childrenMap[sel] ?? [],
    _computed: styleProps,
  };
}

function wireEnv(el: ReturnType<typeof makeNode>, parent: ReturnType<typeof makeNode>) {
  const view = {
    getComputedStyle: (node: ReturnType<typeof makeNode>) => node._computed,
  };
  Object.assign(el, {
    parentElement: parent,
    ownerDocument: { defaultView: view },
  });
}

describe("adjustFloatingCloudRowPosition", () => {
  const selectors = {
    appButtonsSel: ".AppButtons",
    cloudRowSel: ".CloudStatusRow",
    menuBtnSel: ".MenuButton",
  };

  it("shifts an absolutely positioned cloud icon left of AppButtons (Clean Gameview + Uninstall)", () => {
    // Exact geometry measured live from SteamOS Game Mode + Clean Gameview:
    // AppButtons spans 1282..1456 (Controller 1292..1340, Gear 1350..1398, Uninstall 1408..1456).
    // Clean Gameview places CloudStatusRow at right:152px → x=1310..1358, overlapping Controller.
    const controller = makeNode({ left: 1292, top: 739, width: 48, height: 48 });
    const gear = makeNode({ left: 1350, top: 739, width: 48, height: 48 });
    const uninstall = makeNode({ left: 1408, top: 739, width: 48, height: 48 });
    const appBtns = makeNode(
      { left: 1282, top: 739, width: 174, height: 48 },
      {},
      { ".MenuButton": [controller, gear, uninstall] },
    );
    const cloud = makeNode(
      { left: 1310, top: 739, width: 48, height: 48 },
      { position: "absolute", right: "152px" },
    );
    const parent = makeNode(
      { left: 0, top: 723, width: 1498, height: 883 },
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    // 1358 - 1282 = 76px shift → 152 + 76 = 228px (cloud sits at 1234..1282, 10px left of Controller)
    expect(cloud.inline.get("right")).toEqual({
      value: "228px",
      priority: "important",
    });
  });

  it("preserves a 10px gap even when Controller has no wrapper left margin", () => {
    const controller = makeNode({ left: 1292, top: 739, width: 48, height: 48 });
    const appBtns = makeNode(
      { left: 1292, top: 739, width: 164, height: 48 },
      {},
      { ".MenuButton": [controller] },
    );
    const cloud = makeNode(
      { left: 1310, top: 739, width: 48, height: 48 },
      { position: "absolute", right: "152px" },
    );
    const parent = makeNode(
      { left: 0, top: 723, width: 1498, height: 883 },
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    expect(cloud.inline.get("right")).toEqual({
      value: "228px",
      priority: "important",
    });
  });

  it("does nothing for normal-flow rows in vanilla Steam", () => {
    const appBtns = makeNode({ left: 1282, top: 739, width: 174, height: 48 });
    const cloud = makeNode(
      { left: 0, top: 800, width: 1498, height: 28 },
      { position: "static", right: "auto" },
    );
    const parent = makeNode(
      { left: 0, top: 723, width: 1498, height: 883 },
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    expect(cloud.inline.has("right")).toBe(false);
  });

  it("clears a preceding floating Steam CloudStatusRow on native Steam games", () => {
    const appBtns = makeNode({ left: 1340, top: 739, width: 116, height: 48 });
    const steamCloud = makeNode({ left: 1292, top: 739, width: 48, height: 48 });
    const p2pCloud = makeNode(
      { left: 1310, top: 739, width: 48, height: 48 },
      { position: "absolute", right: "152px" },
    );
    const parent = makeNode(
      { left: 0, top: 723, width: 1498, height: 883 },
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [steamCloud, p2pCloud] },
    );
    wireEnv(p2pCloud, parent);

    adjustFloatingCloudRowPosition(p2pCloud as unknown as HTMLElement, selectors);

    // steamCloud.left (1292) - 10 = 1282 → shift = 1358 - 1282 = 76 → 228px
    expect(p2pCloud.inline.get("right")).toEqual({
      value: "228px",
      priority: "important",
    });
  });

  it("does not shift when the floating cloud icon is already clear of AppButtons", () => {
    const appBtns = makeNode({ left: 1340, top: 739, width: 116, height: 48 });
    const cloud = makeNode(
      { left: 1200, top: 739, width: 48, height: 48 },
      { position: "absolute", right: "250px" },
    );
    const parent = makeNode(
      { left: 0, top: 723, width: 1498, height: 883 },
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    expect(cloud.inline.has("right")).toBe(false);
  });
});
