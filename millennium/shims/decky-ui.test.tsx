/**
 * Regression tests for the Millennium v3 `@decky/ui` compatibility shim.
 *
 * Pins three Desktop-Steam bugs that broke settings panels under Millennium:
 *  1. Steam's legacy Desktop `ToggleField` (`DialogToggleField`) ignores
 *     `props.checked` updates unless `controlled` is true; our shim composes
 *     `<Field>` + Steam's modern controlled `<Toggle value={...} />` so every
 *     settings toggle reflects prop changes immediately.
 *  2. Steam's Desktop `Dropdown` ignores `props.selectedOption` updates unless
 *     `controlled: true` is passed.
 *  3. Steam's GamepadUI `Focusable` expects a Gamepad navigation context that
 *     does not exist in Desktop Steam; our shim renders a plain `<div>` and
 *     strips gamepad-only props.
 */
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Dropdown, Field, Focusable, showModal, Toggle, ToggleField } from "./decky-ui";
import { definePlugin, MILLENNIUM_THEME_COMPAT_CSS } from "./decky-api";

type ForwardRefComponent = {
  render: (props: Record<string, unknown>, ref: unknown) => NodeDesc;
};
type NodeDesc = {
  type: unknown;
  props: Record<string, unknown>;
  children?: unknown[];
};

function renderForwardRef(
  comp: unknown,
  props: Record<string, unknown>,
  ref: unknown = null,
): NodeDesc {
  return (comp as ForwardRefComponent).render(props, ref);
}

describe("Millennium @decky/ui shims", () => {
  const g = globalThis as unknown as {
    window?: { MILLENNIUM_API?: Record<string, unknown> };
  };
  let prevWindow: { MILLENNIUM_API?: Record<string, unknown> } | undefined;

  beforeEach(() => {
    prevWindow = g.window;
    g.window = {};
  });

  afterEach(() => {
    if (prevWindow === undefined) {
      delete g.window;
    } else {
      g.window = prevWindow;
    }
  });

  it("ToggleField renders a controlled Toggle inside Field and forwards checked transitions", () => {
    const FakeField = vi.fn();
    const FakeToggle = vi.fn();
    g.window!.MILLENNIUM_API = { Field: FakeField, Toggle: FakeToggle };

    const onChange = vi.fn();

    const offTree = renderForwardRef(ToggleField, {
      label: "Enable Peer Save Sync",
      description: "Sync across devices",
      checked: false,
      disabled: false,
      onChange,
    });
    expect(offTree.type).toBe(Field);
    expect(offTree.props.label).toBe("Enable Peer Save Sync");
    expect(offTree.props.inlineWrap).toBe("keep-inline");
    expect(offTree.props.bottomSeparator).toBe("standard");
    const offToggleNode = offTree.children?.[0] as NodeDesc;
    expect(offToggleNode.type).toBe(Toggle);
    expect(offToggleNode.props.value).toBe(false);

    (offToggleNode.props.onChange as (v: boolean) => void)(true);
    expect(onChange).toHaveBeenCalledWith(true);

    const onTree = renderForwardRef(ToggleField, {
      label: "Enable Peer Save Sync",
      checked: true,
      disabled: false,
      onChange,
    });
    const onToggleNode = onTree.children?.[0] as NodeDesc;
    expect(onToggleNode.props.value).toBe(true);

    onChange.mockClear();
    const disabledTree = renderForwardRef(ToggleField, {
      label: "Enable Peer Save Sync",
      checked: true,
      disabled: true,
      onChange,
    });
    const disabledToggle = disabledTree.children?.[0] as NodeDesc;
    expect(disabledToggle.props.disabled).toBe(true);
    (disabledToggle.props.onChange as (v: boolean) => void)(false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("Toggle fallback renders an accessible switch when MILLENNIUM_API.Toggle is absent", () => {
    g.window!.MILLENNIUM_API = {};
    const onChange = vi.fn();
    const wrapped = renderForwardRef(Toggle, {
      value: false,
      disabled: false,
      onChange,
    });
    const FallbackComp = wrapped.type as (p: Record<string, unknown>) => NodeDesc;
    const btn = FallbackComp(wrapped.props);
    expect(btn.type).toBe("button");
    expect(btn.props.role).toBe("switch");
    expect(btn.props["aria-checked"]).toBe(false);
    expect((btn.props.style as Record<string, string>).background).toContain("--se-selected");
    (btn.props.onClick as () => void)();
    expect(onChange).toHaveBeenCalledWith(true);

    const wrappedOn = renderForwardRef(Toggle, {
      value: true,
      disabled: false,
      onChange,
    });
    const btnOn = (wrappedOn.type as (p: Record<string, unknown>) => NodeDesc)(wrappedOn.props);
    expect(btnOn.props["aria-checked"]).toBe(true);
    expect((btnOn.props.style as Record<string, string>).background).toContain("--se-accent");
    const knobOn = (btnOn.children?.[0] ?? btnOn.props.children) as NodeDesc;
    expect((knobOn.props.style as Record<string, string>).transform).toContain("translateX(");
  });

  it("definePlugin wraps content with Steam Enhanced compatibility root and CSS", async () => {
    const entry = definePlugin(() => ({
      name: "Unifideck",
      icon: "icon",
      content: "panel-body",
    }));
    const out = await entry();
    const root = out.content as unknown as NodeDesc;
    expect(root.type).toBe("div");
    expect(root.props.id).toBe("unifideck-millennium-root");
    expect(MILLENNIUM_THEME_COMPAT_CSS).toContain(
      "#unifideck-millennium-root .unifideck-store-row-options",
    );
    expect(MILLENNIUM_THEME_COMPAT_CSS).toContain(
      "#unifideck-millennium-root .unifideck-store-auth-button.connected",
    );
  });

  it("Dropdown forces controlled=true on Steam's Desktop Dropdown", () => {
    const FakeDropdown = vi.fn();
    g.window!.MILLENNIUM_API = { Dropdown: FakeDropdown };

    const tree = renderForwardRef(Dropdown, {
      rgOptions: [{ data: "en-US", label: "English" }],
      selectedOption: "en-US",
      onChange: vi.fn(),
    });
    expect(tree.type).toBe(FakeDropdown);
    expect(tree.props.controlled).toBe(true);
    expect(tree.props.selectedOption).toBe("en-US");
  });

  it("Focusable renders a plain div and strips Gamepad-only props", () => {
    const onActivate = vi.fn();
    const tree = renderForwardRef(Focusable, {
      "flow-children": "grid",
      noFocusRing: true,
      focusWithinClassName: "focused",
      className: "store-list",
      onActivate,
      children: "rows",
    });
    expect(tree.type).toBe("div");
    expect(tree.props.className).toBe("store-list");
    expect("flow-children" in tree.props).toBe(false);
    expect("noFocusRing" in tree.props).toBe(false);
    expect("focusWithinClassName" in tree.props).toBe(false);
    expect(tree.props.onClick).toBe(onActivate);
  });

  it("shift-left gate: no shim outside decky-ui.tsx reads raw GamepadUI api.Focusable/ToggleField/Dropdown", () => {
    const shimsDir = path.dirname(new URL(import.meta.url).pathname);
    const files = fs
      .readdirSync(shimsDir)
      .filter(
        (f) =>
          (f.endsWith(".ts") || f.endsWith(".tsx")) &&
          !f.includes(".test.") &&
          f !== "decky-ui.tsx",
      );
    expect(files.length).toBeGreaterThan(0);
    for (const file of files) {
      const src = fs.readFileSync(path.join(shimsDir, file), "utf8");
      expect(src, `${file} must use Desktop-safe Focusable from ./decky-ui`).not.toMatch(
        /\bapi\.Focusable\b/,
      );
      expect(src, `${file} must use controlled ToggleField from ./decky-ui`).not.toMatch(
        /\bapi\.ToggleField\b/,
      );
      expect(src, `${file} must use controlled Dropdown from ./decky-ui`).not.toMatch(
        /\bapi\.Dropdown\b/,
      );
      expect(src, `${file} must use fallback-capable DialogButton from ./decky-ui`).not.toMatch(
        /\bapi\.DialogButton\b/,
      );
      expect(src, `${file} must avoid RTL-unsafe textAlign: "left"`).not.toMatch(
        /textAlign:\s*["']left["']/,
      );
      expect(
        src,
        `${file} must call Desktop-safe showModal from ./decky-ui, not raw api.showModal`,
      ).not.toMatch(/\bapi\.showModal\s*\(/);
    }
  });

  it("showModal always passes a Desktop parentWindow to prevent Millennium findSP() .Root crashes", () => {
    const mockShowModal = vi.fn(() => ({ Close: vi.fn() }));
    const fakeMainWin = { name: "steam-main-window" };
    (
      g.window as unknown as {
        MILLENNIUM_API?: Record<string, unknown>;
        PLUGIN_LIST?: { core?: { mainWindow?: unknown } };
      }
    ).MILLENNIUM_API = { showModal: mockShowModal };
    (
      g.window as unknown as {
        PLUGIN_LIST?: { core?: { mainWindow?: unknown } };
      }
    ).PLUGIN_LIST = { core: { mainWindow: fakeMainWin } };

    showModal("modal-node");
    expect(mockShowModal).toHaveBeenCalledWith("modal-node", fakeMainWin);

    mockShowModal.mockClear();
    delete (g.window as unknown as { PLUGIN_LIST?: unknown }).PLUGIN_LIST;
    showModal("modal-node-2");
    expect(mockShowModal).toHaveBeenCalledWith("modal-node-2", g.window);
  });

  it("showModal breaks Steam Desktop ShowLegacyPopupModal closeModal/handle.Close recursion", () => {
    let injectedClose: (() => void) | undefined;
    const nativeClose = vi.fn();

    // Simulate Steam Desktop's `$r` / `ShowLegacyPopupModal`:
    //   l = content.props.closeModal
    //   d = () => { s.Close(); l?.(); }
    //   s.Close() invokes fnOnClose -> l?.()
    const steamShowModal = vi.fn((content: React.ReactElement<{ closeModal?: () => void }>) => {
      const origPropClose = content.props?.closeModal;
      const s = {
        Close: () => {
          nativeClose();
          origPropClose?.();
        },
      };
      injectedClose = () => {
        s.Close();
        origPropClose?.();
      };
      return s;
    });
    g.window!.MILLENNIUM_API = { showModal: steamShowModal };

    const onConfirm = vi.fn();
    const handle = showModal(
      React.createElement("div", {
        closeModal: () => handle?.Close?.(),
      }),
    ) as { Close?: () => void };

    // Clicking Confirm calls Steam's injected closeModal, then onConfirm.
    // Without the shared once-only latch this threw RangeError before onConfirm ran.
    expect(() => {
      injectedClose?.();
      onConfirm();
    }).not.toThrow();
    expect(nativeClose).toHaveBeenCalledTimes(1);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it("shift-left gate: no src/ caller passes re-entrant closeModal={() => handle?.Close()} to showModal", () => {
    const srcRoot = path.resolve(path.dirname(new URL(import.meta.url).pathname), "../../src");
    const walk = (dir: string): string[] => {
      const out: string[] = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) out.push(...walk(full));
        else if (
          (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) &&
          !entry.name.includes(".test.")
        ) {
          out.push(full);
        }
      }
      return out;
    };
    const offenders: string[] = [];
    for (const file of walk(srcRoot)) {
      const text = fs.readFileSync(file, "utf8");
      if (/closeModal\s*(?:=\s*\{|:)\s*\(\)\s*=>\s*\w+\??\.Close\s*\(/.test(text)) {
        offenders.push(path.relative(srcRoot, file));
      }
    }
    expect(
      offenders,
      "Pass closeModal={() => {}} to showModal() — Steam injects its own closeModal; calling handle.Close() inside closeModal recurses on Desktop Steam",
    ).toEqual([]);
  });
});
