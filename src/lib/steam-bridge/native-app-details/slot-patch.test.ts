import { describe, expect, it } from "vitest";
import { patchGetter, patchSlot } from "./slot-patch";

type Render = (x: number) => string;

describe("patchSlot", () => {
  it("wraps and restores", () => {
    const owner: { render: Render } = { render: (x) => `orig ${x}` };
    const original = owner.render;
    const undo = patchSlot<Render>(owner, "render", (orig) => (x) => `ours ${orig(x)}`);
    expect(owner.render(1)).toBe("ours orig 1");
    undo();
    expect(owner.render).toBe(original);
  });

  it("never wraps a wrapper left by a previous plugin instance", () => {
    const owner: { render: Render } = { render: (x) => `orig ${x}` };
    // First instance installs, then the plugin reloads without teardown.
    patchSlot<Render>(owner, "render", (orig) => (x) => `old ${orig(x)}`);
    const undo = patchSlot<Render>(owner, "render", (orig) => (x) => `new ${orig(x)}`);
    expect(owner.render(2)).toBe("new orig 2");
    undo();
    expect(owner.render(2)).toBe("orig 2");
  });

  it("does not clobber a foreign patch layered on top", () => {
    const owner: { render: Render } = { render: (x) => `orig ${x}` };
    const undo = patchSlot<Render>(owner, "render", (orig) => (x) => `ours ${orig(x)}`);
    const ours = owner.render;
    const foreign: Render = (x) => `foreign ${ours(x)}`;
    owner.render = foreign;
    undo();
    expect(owner.render).toBe(foreign);
  });
});

describe("patchGetter", () => {
  class Button {
    calls = 0;
  }
  Object.defineProperty(Button.prototype, "OnClick", {
    configurable: true,
    get(this: Button) {
      const bound = () => {
        this.calls++;
      };
      Object.defineProperty(this, "OnClick", { value: bound });
      return bound;
    },
  });

  it("replaces the getter and restores the original", () => {
    const original = Object.getOwnPropertyDescriptor(Button.prototype, "OnClick");
    const undo = patchGetter(
      Button.prototype,
      "OnClick",
      () =>
        function () {
          return () => "ours";
        },
    );
    expect((new Button() as unknown as { OnClick: () => string }).OnClick()).toBe("ours");
    undo();
    expect(Object.getOwnPropertyDescriptor(Button.prototype, "OnClick")).toEqual(original);
  });

  it("refuses a slot that is not a configurable accessor", () => {
    const proto = { OnClick: () => undefined };
    expect(() => patchGetter(proto, "OnClick", (g) => g)).toThrow();
  });

  it("does not clobber the prototype accessor when read on the prototype or a subclass prototype", () => {
    const seen: string[] = [];
    class ActionButton {
      props: { overview: string };
      constructor(overview: string) {
        this.props = { overview };
      }
    }
    Object.defineProperty(ActionButton.prototype, "ShowStreamingMenu", {
      configurable: true,
      get(this: ActionButton) {
        const bound = () => {
          seen.push(this.props.overview);
        };
        if (!Object.prototype.hasOwnProperty.call(this, "ShowStreamingMenu")) {
          Object.defineProperty(this, "ShowStreamingMenu", { value: bound });
        }
        return bound;
      },
    });
    class SubActionButton extends ActionButton {}

    const undo = patchGetter(
      ActionButton.prototype,
      "ShowStreamingMenu",
      (originalGet) =>
        function (this: unknown) {
          const self = this as ActionButton;
          const native = originalGet.call(Object.create(self)) as () => void;
          const wrapped = () => native();
          Object.defineProperty(self, "ShowStreamingMenu", {
            value: wrapped,
            configurable: true,
            writable: true,
          });
          return wrapped;
        },
    );

    try {
      // Simulate another plugin probing `cls.prototype.ShowStreamingMenu` / `Sub.prototype.ShowStreamingMenu`
      expect(
        typeof (ActionButton.prototype as unknown as { ShowStreamingMenu: unknown })
          .ShowStreamingMenu,
      ).toBe("function");
      expect(
        typeof (SubActionButton.prototype as unknown as { ShowStreamingMenu: unknown })
          .ShowStreamingMenu,
      ).toBe("function");

      // Neither prototype should have been overwritten with a cached data property
      expect(
        typeof Object.getOwnPropertyDescriptor(ActionButton.prototype, "ShowStreamingMenu")?.get,
      ).toBe("function");
      expect(
        Object.getOwnPropertyDescriptor(SubActionButton.prototype, "ShowStreamingMenu"),
      ).toBeUndefined();

      // Instances of both the base class and subclass still read their own `props.overview`
      const baseInst = new ActionButton("steam-game");
      (baseInst as unknown as { ShowStreamingMenu: () => void }).ShowStreamingMenu();

      const subInst = new SubActionButton("sub-game");
      (subInst as unknown as { ShowStreamingMenu: () => void }).ShowStreamingMenu();

      expect(seen).toEqual(["steam-game", "sub-game"]);
    } finally {
      undo();
    }
  });
});
