import { describe, expect, it, vi } from "vitest";
import { attachFloatingCloudNavigation, resolveFloatingCloudNavTarget } from "./cloud-row-nav";

type Box = readonly [x: number, y: number, width: number, height: number];

const DIR_UP = 9;
const DIR_DOWN = 10;
const DIR_LEFT = 11;
const DIR_RIGHT = 12;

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

interface FakeNode {
  box: Box;
  classes: Set<string>;
  position: string;
  childrenMap: Record<string, FakeNode[]>;
  descendants: Set<FakeNode>;
  parentElement: FakeNode | null;
  ownerDocument: { defaultView: unknown };
  focus: ReturnType<typeof vi.fn>;
  listeners: Map<string, Array<(e: Event) => void>>;
  classList: { contains: (c: string) => boolean };
  getBoundingClientRect: () => DOMRect;
  querySelector: (sel: string) => FakeNode | null;
  querySelectorAll: (sel: string) => FakeNode[];
  contains: (other: unknown) => boolean;
  addEventListener: (type: string, fn: (e: Event) => void) => void;
  removeEventListener: (type: string, fn: (e: Event) => void) => void;
  dispatch: (
    type: string,
    detail: unknown,
    target: FakeNode,
  ) => {
    stopped: boolean;
    prevented: boolean;
  };
}

function makeNode(
  box: Box,
  opts: {
    classes?: string[];
    position?: string;
    childrenMap?: Record<string, FakeNode[]>;
    descendants?: FakeNode[];
  } = {},
): FakeNode {
  const classes = new Set(opts.classes ?? []);
  const descendants = new Set(opts.descendants ?? []);
  const listeners = new Map<string, Array<(e: Event) => void>>();
  const node: FakeNode = {
    box,
    classes,
    position: opts.position ?? "static",
    childrenMap: opts.childrenMap ?? {},
    descendants,
    parentElement: null,
    ownerDocument: { defaultView: null },
    focus: vi.fn(),
    listeners,
    classList: { contains: (c) => classes.has(c) },
    getBoundingClientRect: () => makeRect(box),
    querySelector: (sel) => node.childrenMap[sel]?.[0] ?? null,
    querySelectorAll: (sel) => node.childrenMap[sel] ?? [],
    contains: (other) =>
      other === node ||
      node.descendants.has(other as FakeNode) ||
      Array.from(node.descendants).some((d) => d.contains(other)),
    addEventListener: (type, fn) => {
      const list = listeners.get(type) ?? [];
      list.push(fn);
      listeners.set(type, list);
    },
    removeEventListener: (type, fn) => {
      const list = listeners.get(type) ?? [];
      listeners.set(
        type,
        list.filter((f) => f !== fn),
      );
    },
    dispatch: (type, detail, target) => {
      let stopped = false;
      let prevented = false;
      const evt = {
        type,
        detail,
        target,
        stopPropagation: () => {
          stopped = true;
        },
        preventDefault: () => {
          prevented = true;
        },
      } as unknown as Event;
      for (const fn of listeners.get(type) ?? []) fn(evt);
      return { stopped, prevented };
    },
  };
  return node;
}

function buildScene(cloudPosition: string, cloudBox: Box) {
  const playBtn = makeNode([42, 739, 200, 48], { classes: ["Focusable"] });
  const actionPanel = makeNode([42, 739, 200, 48], {
    childrenMap: { ".Focusable, button": [playBtn] },
    descendants: [playBtn],
  });
  const controllerBtn = makeNode([1292, 739, 48, 48], {
    classes: ["Focusable", "MenuButton"],
  });
  const gearBtn = makeNode([1350, 739, 48, 48], {
    classes: ["Focusable", "MenuButton"],
  });
  const uninstallBtn = makeNode([1408, 739, 48, 48], {
    classes: ["Focusable", "MenuButton"],
  });
  const appBtns = makeNode([1282, 739, 174, 48], {
    childrenMap: {
      ".MenuButton": [controllerBtn, gearBtn, uninstallBtn],
      ".Focusable, button": [controllerBtn, gearBtn, uninstallBtn],
    },
    descendants: [controllerBtn, gearBtn, uninstallBtn],
  });
  const cloud = makeNode(cloudBox, {
    classes: ["Focusable", "CloudStatusRow"],
    position: cloudPosition,
  });
  const parent = makeNode([0, 723, 1498, 883], {
    childrenMap: {
      ".AppButtons": [appBtns],
      ".ActionPanel": [actionPanel],
      ".CloudStatusRow": [cloud],
    },
    descendants: [actionPanel, appBtns, cloud],
  });
  const view = {
    getComputedStyle: (n: FakeNode) => ({ position: n.position }),
  };
  for (const n of [
    parent,
    actionPanel,
    playBtn,
    appBtns,
    controllerBtn,
    gearBtn,
    uninstallBtn,
    cloud,
  ]) {
    n.ownerDocument = { defaultView: view };
  }
  cloud.parentElement = parent;
  return {
    parent,
    playBtn,
    controllerBtn,
    gearBtn,
    uninstallBtn,
    cloud,
    selectors: {
      appButtonsSel: ".AppButtons",
      actionButtonSel: ".ActionPanel",
      cloudRowSel: ".CloudStatusRow",
      menuBtnSel: ".MenuButton",
    },
  };
}

describe("floating cloud horizontal gamepad navigation", () => {
  it("routes Controller ← Cloud ← Play and Play → Cloud → Controller when floating inline", () => {
    const s = buildScene("absolute", [1234, 739, 48, 48]);
    const el = s.cloud as unknown as HTMLElement;

    // Controller + Left → Cloud
    expect(
      resolveFloatingCloudNavTarget(
        el,
        s.controllerBtn as unknown as HTMLElement,
        DIR_LEFT,
        s.selectors,
      ),
    ).toBe(s.cloud);

    // Cloud + Left → Play
    expect(
      resolveFloatingCloudNavTarget(el, s.cloud as unknown as HTMLElement, DIR_LEFT, s.selectors),
    ).toBe(s.playBtn);

    // Play + Right → Cloud
    expect(
      resolveFloatingCloudNavTarget(
        el,
        s.playBtn as unknown as HTMLElement,
        DIR_RIGHT,
        s.selectors,
      ),
    ).toBe(s.cloud);

    // Cloud + Right → Controller
    expect(
      resolveFloatingCloudNavTarget(el, s.cloud as unknown as HTMLElement, DIR_RIGHT, s.selectors),
    ).toBe(s.controllerBtn);

    // Gear + Left is left to Steam (steps to Controller naturally)
    expect(
      resolveFloatingCloudNavTarget(el, s.gearBtn as unknown as HTMLElement, DIR_LEFT, s.selectors),
    ).toBeNull();

    // Up/Down are left to Steam
    expect(
      resolveFloatingCloudNavTarget(el, s.cloud as unknown as HTMLElement, DIR_UP, s.selectors),
    ).toBeNull();
    expect(
      resolveFloatingCloudNavTarget(el, s.cloud as unknown as HTMLElement, DIR_DOWN, s.selectors),
    ).toBeNull();
  });

  it("does nothing in vanilla Steam where CloudStatusRow sits below in normal flow", () => {
    const s = buildScene("static", [0, 800, 1498, 28]);
    const el = s.cloud as unknown as HTMLElement;

    expect(
      resolveFloatingCloudNavTarget(
        el,
        s.controllerBtn as unknown as HTMLElement,
        DIR_LEFT,
        s.selectors,
      ),
    ).toBeNull();
    expect(
      resolveFloatingCloudNavTarget(
        el,
        s.playBtn as unknown as HTMLElement,
        DIR_RIGHT,
        s.selectors,
      ),
    ).toBeNull();
  });

  it("consumes vgp_ondirection and calls BTakeFocus on the target NavNode", () => {
    const s = buildScene("absolute", [1234, 739, 48, 48]);
    const cloudTakeFocus = vi.fn(() => true);
    const playTakeFocus = vi.fn(() => true);
    (s.cloud as unknown as Record<string, unknown>).__reactFiber$1 = {
      memoizedState: {
        memoizedState: {
          current: { Element: s.cloud, BTakeFocus: cloudTakeFocus },
        },
      },
    };
    (s.playBtn as unknown as Record<string, unknown>).__reactFiber$1 = {
      memoizedState: {
        memoizedState: {
          current: { Element: s.playBtn, BTakeFocus: playTakeFocus },
        },
      },
    };

    const detach = attachFloatingCloudNavigation(s.cloud as unknown as HTMLElement, s.selectors);

    const r1 = s.parent.dispatch("vgp_ondirection", { button: DIR_LEFT }, s.controllerBtn);
    expect(r1).toEqual({ stopped: true, prevented: true });
    expect(cloudTakeFocus).toHaveBeenCalledWith(0);

    const r2 = s.parent.dispatch("vgp_ondirection", { button: DIR_LEFT }, s.cloud);
    expect(r2).toEqual({ stopped: true, prevented: true });
    expect(playTakeFocus).toHaveBeenCalledWith(0);

    detach();
    const r3 = s.parent.dispatch("vgp_ondirection", { button: DIR_LEFT }, s.controllerBtn);
    expect(r3).toEqual({ stopped: false, prevented: false });
  });
});
