/**
 * @decky/ui compatibility shim for Millennium v3.
 *
 * Re-exports Steam UI components from `window.MILLENNIUM_API` and provides a
 * non-collapsing Desktop-sidebar-friendly `Tabs` component so Unifideck's
 * QuickAccessPanel renders cleanly inside Millennium's Desktop Sidebar
 * (`.MillenniumDesktopSidebar_EditorContent`) without collapsing to 50px.
 */
import React from "react";

type AnyRecord = Record<string, unknown>;

function api(): AnyRecord {
  return (
    (window as unknown as { MILLENNIUM_API?: AnyRecord }).MILLENNIUM_API ?? {}
  );
}

/** Lazy component proxy so lookups survive if Millennium finishes initializing
 *  any lazy Steam webpack export slightly after module import. */
function lazyComponent(name: string): React.ComponentType<AnyRecord> {
  const Wrapped: React.FC<AnyRecord> = (props) => {
    const Comp = api()[name] as React.ComponentType<AnyRecord> | undefined;
    if (!Comp) {
      return null;
    }
    return React.createElement(Comp, props);
  };
  Wrapped.displayName = `Millennium(${name})`;
  return Wrapped;
}

export const ButtonItem = lazyComponent("ButtonItem");
export const ConfirmModal = lazyComponent("ConfirmModal");
export const DialogButton = lazyComponent("DialogButton");
export const Dropdown = lazyComponent("Dropdown");
export const ErrorBoundary = lazyComponent("ErrorBoundary");
export const Field = lazyComponent("Field");
export const Focusable = lazyComponent("Focusable");
export const Marquee = lazyComponent("Marquee");
export const Menu = lazyComponent("Menu");
export const MenuItem = lazyComponent("MenuItem");
export const ModalRoot = lazyComponent("ModalRoot");
export const PanelSection = lazyComponent("PanelSection");
export const PanelSectionRow = lazyComponent("PanelSectionRow");
export const ProgressBarWithInfo = lazyComponent("ProgressBarWithInfo");
export const SliderField = lazyComponent("SliderField");
export const Spinner = lazyComponent("Spinner");
export const TextField = lazyComponent("TextField");
export const Toggle = lazyComponent("Toggle");
export const ToggleField = lazyComponent("ToggleField");

export const GamepadButton = new Proxy(
  {
    INVALID: 0,
    OK: 1,
    CANCEL: 2,
    SECONDARY: 3,
    OPTIONS: 4,
    BUMPER_LEFT: 5,
    BUMPER_RIGHT: 6,
    TRIGGER_LEFT: 7,
    TRIGGER_RIGHT: 8,
    DIR_UP: 9,
    DIR_DOWN: 10,
    DIR_LEFT: 11,
    DIR_RIGHT: 12,
    SELECT: 13,
    START: 14,
    LSTICK_CLICK: 15,
    RSTICK_CLICK: 16,
    LSTICK_TOUCH: 17,
    RSTICK_TOUCH: 18,
    LPAD_TOUCH: 19,
    LPAD_CLICK: 20,
    RPAD_TOUCH: 21,
    RPAD_CLICK: 22,
    REAR_LEFT_UPPER: 23,
    REAR_LEFT_LOWER: 24,
    REAR_RIGHT_UPPER: 25,
    REAR_RIGHT_LOWER: 26,
    STEAM_GUIDE: 27,
    STEAM_QUICK_MENU: 28,
  } as Record<string, number>,
  {
    get(target, prop: string) {
      const real = api().GamepadButton as Record<string, number> | undefined;
      if (real && prop in real) return real[prop];
      return target[prop];
    },
  },
);

export function showModal(...args: unknown[]): unknown {
  const fn = api().showModal as ((...a: unknown[]) => unknown) | undefined;
  return fn?.(...args);
}

export function showContextMenu(...args: unknown[]): unknown {
  const fn = api().showContextMenu as
    | ((...a: unknown[]) => unknown)
    | undefined;
  return fn?.(...args);
}

export interface Tab {
  id: string;
  title: React.ReactNode;
  content: React.ReactNode;
  bTitleAlreadyLocalized?: boolean;
}

export interface TabsProps {
  activeTab: string;
  onShowTab: (tabId: string) => void;
  tabs: Tab[];
}

/**
 * Clean flex-flow Tabs implementation for Millennium's Desktop Sidebar.
 * Steam's built-in Gamepad `Tabs` positions its pane absolutely and expects
 * Decky's `#quickaccess_content_*` fixed-height host, which collapses inside
 * `.MillenniumDesktopSidebar_EditorContent`.
 */
export const Tabs: React.FC<TabsProps> = ({ activeTab, onShowTab, tabs }) => {
  const current = tabs.find((t) => t.id === activeTab) ?? tabs[0];
  return (
    <div
      className="unifideck-millennium-tabs"
      style={{
        display: "flex",
        flexDirection: "column",
        width: "100%",
        minHeight: "100%",
      }}
    >
      <div
        role="tablist"
        style={{
          display: "flex",
          gap: 6,
          padding: "6px 8px 10px",
          borderBottom: "1px solid rgba(255, 255, 255, 0.1)",
          marginBottom: 8,
        }}
      >
        {tabs.map((tab) => {
          const active = tab.id === current?.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onShowTab(tab.id)}
              style={{
                flex: 1,
                minWidth: 0,
                padding: "8px 10px",
                borderRadius: 4,
                border: active
                  ? "1px solid rgba(103, 193, 245, 0.65)"
                  : "1px solid rgba(255, 255, 255, 0.12)",
                background: active
                  ? "rgba(103, 193, 245, 0.22)"
                  : "rgba(255, 255, 255, 0.06)",
                color: active ? "#ffffff" : "rgba(255, 255, 255, 0.78)",
                cursor: "pointer",
                fontWeight: active ? 600 : 400,
                fontSize: "0.9em",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {tab.title}
            </button>
          );
        })}
      </div>
      <div
        role="tabpanel"
        style={{
          display: "flex",
          flexDirection: "column",
          width: "100%",
          paddingBottom: 24,
        }}
      >
        {current?.content}
      </div>
    </div>
  );
};
