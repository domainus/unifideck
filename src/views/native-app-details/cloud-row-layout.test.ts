import { describe, expect, it } from "vitest";
import { adjustFloatingCloudRowPosition } from "./cloud-row-layout";

type Box = readonly [x: number, y: number, width: number, height: number];

function makeRect([x, y, width, height]: Box): DOMRect {
  return {
    x,
    y,
    left: x,
    top: y,
    width,
    height,
    right: x + width,
    bottom: y + height,
    toJSON: () => ({}),
  } as DOMRect;
}

function makeComputed(position: string, rightEdge: string): Record<string, string> {
  const styles: Record<string, string> = { position };
  styles["right"] = rightEdge;
  return styles;
}

function makeNode(
  box: Box,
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
    getBoundingClientRect: () => makeRect(box),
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
    const controller = makeNode([1292, 739, 48, 48]);
    const gear = makeNode([1350, 739, 48, 48]);
    const uninstall = makeNode([1408, 739, 48, 48]);
    const appBtns = makeNode(
      [1282, 739, 174, 48],
      {},
      { ".MenuButton": [controller, gear, uninstall] },
    );
    const cloud = makeNode([1310, 739, 48, 48], makeComputed("absolute", "152px"));
    const parent = makeNode(
      [0, 723, 1498, 883],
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
    const controller = makeNode([1292, 739, 48, 48]);
    const appBtns = makeNode([1292, 739, 164, 48], {}, { ".MenuButton": [controller] });
    const cloud = makeNode([1310, 739, 48, 48], makeComputed("absolute", "152px"));
    const parent = makeNode(
      [0, 723, 1498, 883],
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
    const appBtns = makeNode([1282, 739, 174, 48]);
    const cloud = makeNode([0, 800, 1498, 28], makeComputed("static", "auto"));
    const parent = makeNode(
      [0, 723, 1498, 883],
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    expect(cloud.inline.has("right")).toBe(false);
  });

  it("clears a preceding floating Steam CloudStatusRow on native Steam games", () => {
    const appBtns = makeNode([1340, 739, 116, 48]);
    const steamCloud = makeNode([1292, 739, 48, 48]);
    const p2pCloud = makeNode([1310, 739, 48, 48], makeComputed("absolute", "152px"));
    const parent = makeNode(
      [0, 723, 1498, 883],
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
    const appBtns = makeNode([1340, 739, 116, 48]);
    const cloud = makeNode([1200, 739, 48, 48], makeComputed("absolute", "250px"));
    const parent = makeNode(
      [0, 723, 1498, 883],
      {},
      { ".AppButtons": [appBtns], ".CloudStatusRow": [cloud] },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, selectors);

    expect(cloud.inline.has("right")).toBe(false);
  });

  it("reserves padding-inline-end on StatusAndStats and keeps a 10px gap from Uninstall", () => {
    // Exact geometry measured live from Steam Deck OLED + Clean Gameview:
    // StatusAndStats spans 250..640; Uninstall sits at 656..714 inside AppButtons (656..830).
    // Clean Gameview starts cloud at right:152px (x=665..713).
    const uninstall = makeNode([656, 430, 58, 48]);
    const controller = makeNode([724, 430, 48, 48]);
    const gear = makeNode([782, 430, 48, 48]);
    const appBtns = makeNode(
      [656, 430, 174, 48],
      {},
      {
        ".MenuButton": [controller, gear],
        "[data-unifideck-uninstall]": [uninstall],
      },
    );
    const stats = makeNode([250, 431, 390, 46]);
    const cloud = makeNode([665, 430, 48, 48], makeComputed("absolute", "152px"));
    const parent = makeNode(
      [0, 414, 854, 574],
      {},
      {
        ".AppButtons": [appBtns],
        ".CloudStatusRow": [cloud],
        ".StatusAndStats": [stats],
      },
    );
    wireEnv(cloud, parent);

    adjustFloatingCloudRowPosition(cloud as unknown as HTMLElement, {
      ...selectors,
      statusAndStatsSel: ".StatusAndStats",
    });

    // Uninstall.left (656) - 10 = 646 → shift = 713 - 646 = 67 → right = 219px (cloud 598..646)
    expect(cloud.inline.get("right")).toEqual({
      value: "219px",
      priority: "important",
    });
    // StatusAndStats.right (640) overlaps (598 - 10 = 588) by 52px → padding-inline-end: 52px
    expect(stats.inline.get("padding-inline-end")).toEqual({
      value: "52px",
      priority: "important",
    });
  });
});
