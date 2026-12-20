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

/** Gamepad-only props stripped when rendering Desktop-safe DOM fallbacks. */
const GAMEPAD_ONLY_PROPS = new Set([
  "flow-children",
  "onActivate",
  "onCancel",
  "onGamepadFocus",
  "onGamepadBlur",
  "onGamepadDirection",
  "onButtonDown",
  "onButtonUp",
  "onSecondaryButton",
  "onSecondaryActionDescription",
  "onOKActionDescription",
  "onCancelActionDescription",
  "focusWithinClassName",
  "focusClassName",
  "noFocusRing",
  "retainFocus",
  "navEntryPreferPosition",
  "preferredFocus",
  "autoFocus",
]);

function domProps(props: AnyRecord): AnyRecord {
  const out: AnyRecord = {};
  for (const [k, v] of Object.entries(props)) {
    if (!GAMEPAD_ONLY_PROPS.has(k)) {
      out[k] = v;
    }
  }
  return out;
}

/** Lazy component proxy with optional Desktop fallback so missing Steam
 *  exports on newer Vite builds never silently disappear (return null). */
function lazyComponent(
  name: string,
  fallback?: React.ComponentType<AnyRecord>,
): React.ComponentType<AnyRecord> {
  const Wrapped = React.forwardRef<unknown, AnyRecord>((props, ref) => {
    const Comp = api()[name] as React.ComponentType<AnyRecord> | undefined;
    if (Comp) {
      return React.createElement(Comp, ref != null ? { ...props, ref } : props);
    }
    if (fallback) {
      return React.createElement(
        fallback,
        ref != null ? { ...props, ref } : props,
      );
    }
    return null;
  });
  Wrapped.displayName = `Millennium(${name})`;
  return Wrapped as unknown as React.ComponentType<AnyRecord>;
}

const FallbackButton: React.FC<AnyRecord> = ({
  children,
  onClick,
  disabled,
  style,
  className,
  ...rest
}) => (
  <button
    type="button"
    disabled={Boolean(disabled)}
    onClick={onClick as React.MouseEventHandler<HTMLButtonElement> | undefined}
    className={className as string | undefined}
    style={{
      display: "inline-flex",
      alignItems: "center",
      justifyContent: "center",
      gap: 6,
      padding: "6px 12px",
      minHeight: "var(--se-control-h, 34px)",
      borderRadius: "var(--se-radius-md, 4px)",
      border: "1px solid var(--se-hairline, rgba(255,255,255,0.16))",
      background: "var(--se-field, rgba(255,255,255,0.1))",
      color: "var(--se-text, #fff)",
      cursor: disabled ? "default" : "pointer",
      opacity: disabled ? 0.5 : 1,
      fontSize: "var(--se-fs-base, 13px)",
      ...(style as React.CSSProperties | undefined),
    }}
    {...domProps(rest)}
  >
    {children as React.ReactNode}
  </button>
);

const FallbackField: React.FC<AnyRecord> = ({
  label,
  description,
  children,
  bottomSeparator,
  style,
}) => (
  <div
    style={{
      display: "flex",
      flexDirection: "column",
      gap: 4,
      padding: "10px 6px",
      boxShadow:
        bottomSeparator === "none"
          ? undefined
          : "var(--se-rule-bottom, inset 0 -1px 0 rgba(255,255,255,0.08))",
      ...(style as React.CSSProperties | undefined),
    }}
  >
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: 12,
      }}
    >
      <div style={{ flex: 1, minWidth: 0 }}>
        {label != null && (
          <div
            style={{
              fontSize: "var(--se-fs-md, 14px)",
              fontWeight: 600,
              lineHeight: 1.35,
              color: "var(--se-text-strong, #fff)",
            }}
          >
            {label as React.ReactNode}
          </div>
        )}
        {description != null && (
          <div
            style={{
              marginTop: 2,
              fontSize: "var(--se-fs-sm, 12px)",
              lineHeight: 1.4,
              color: "var(--se-text-muted, rgba(255,255,255,0.72))",
            }}
          >
            {description as React.ReactNode}
          </div>
        )}
      </div>
      {children as React.ReactNode}
    </div>
  </div>
);

const FallbackToggle: React.FC<AnyRecord> = ({
  value,
  checked,
  disabled,
  onChange,
}) => {
  const isOn = Boolean(value ?? checked);
  const isDisabled = Boolean(disabled);
  return (
    <button
      type="button"
      role="switch"
      className="unifideck-toggle-switch"
      aria-checked={isOn}
      disabled={isDisabled}
      onClick={() => {
        if (!isDisabled) {
          (onChange as ((v: boolean) => void) | undefined)?.(!isOn);
        }
      }}
      style={{
        position: "relative",
        width: "var(--se-switch-w, 38px)",
        minWidth: "var(--se-switch-w, 38px)",
        height: "var(--se-switch-h, 22px)",
        borderRadius: "var(--se-radius-pill, 999px)",
        border: "none",
        padding: 0,
        flexShrink: 0,
        cursor: isDisabled ? "default" : "pointer",
        opacity: isDisabled ? 0.5 : 1,
        background: isOn
          ? "var(--se-accent, #1a9fff)"
          : "var(--se-selected, rgba(255,255,255,0.22))",
        transition: "background 120ms ease",
      }}
    >
      <span
        style={{
          position: "absolute",
          top: "calc((var(--se-switch-h, 22px) - var(--se-switch-knob, 16px)) / 2)",
          insetInlineStart:
            "calc((var(--se-switch-h, 22px) - var(--se-switch-knob, 16px)) / 2)",
          width: "var(--se-switch-knob, 16px)",
          height: "var(--se-switch-knob, 16px)",
          borderRadius: "50%",
          background: isOn
            ? "var(--se-bg-ink, #ffffff)"
            : "var(--se-text-muted, #ffffff)",
          transform: isOn
            ? "translateX(calc(var(--se-switch-w, 38px) - var(--se-switch-h, 22px)))"
            : "none",
          transition: "transform 120ms ease, background 120ms ease",
        }}
      />
    </button>
  );
};

export interface DropdownOption {
  data: unknown;
  label?: React.ReactNode;
}

const FallbackDropdown: React.FC<AnyRecord> = ({
  rgOptions,
  selectedOption,
  disabled,
  onChange,
}) => {
  const opts = Array.isArray(rgOptions) ? (rgOptions as DropdownOption[]) : [];
  const selectedIdx = Math.max(
    0,
    opts.findIndex((o) => o.data === selectedOption),
  );
  return (
    <select
      value={String(selectedIdx)}
      disabled={Boolean(disabled)}
      onChange={(e) => {
        const picked = opts[Number(e.target.value)];
        if (picked) {
          (onChange as ((opt: DropdownOption) => void) | undefined)?.(picked);
        }
      }}
      style={{
        width: "100%",
        padding: "6px 8px",
        borderRadius: 4,
        border: "1px solid rgba(255,255,255,0.18)",
        background: "rgba(0,0,0,0.35)",
        color: "#ffffff",
        fontSize: 13,
      }}
    >
      {opts.map((opt, idx) => (
        <option key={idx} value={String(idx)}>
          {String(opt.label ?? opt.data ?? "")}
        </option>
      ))}
    </select>
  );
};

const FallbackTextField: React.FC<AnyRecord> = ({
  label,
  description,
  value,
  disabled,
  onChange,
  bIsPassword,
  placeholder,
}) => (
  <FallbackField label={label} description={description}>
    <input
      type={bIsPassword ? "password" : "text"}
      value={value == null ? "" : String(value)}
      disabled={Boolean(disabled)}
      placeholder={placeholder as string | undefined}
      onChange={
        onChange as React.ChangeEventHandler<HTMLInputElement> | undefined
      }
      style={{
        width: "100%",
        padding: "6px 8px",
        borderRadius: 4,
        border: "1px solid rgba(255,255,255,0.18)",
        background: "rgba(0,0,0,0.35)",
        color: "#ffffff",
        fontSize: 13,
      }}
    />
  </FallbackField>
);

const FallbackSpinner: React.FC<AnyRecord> = ({ style }) => (
  <span
    style={{
      display: "inline-block",
      fontSize: 12,
      opacity: 0.75,
      ...(style as React.CSSProperties | undefined),
    }}
  >
    …
  </span>
);

/**
 * Desktop-safe Focusable container.
 *
 * Steam's GamepadUI `Focusable` expects an active Gamepad focus-navigation
 * context, which does not exist inside Millennium's Desktop Sidebar — using
 * it directly emits `"No navigator context found!"` and can collapse or hide
 * child lists like Store Connections. Rendering a plain `<div>` keeps click,
 * hover, flex/grid layout, and refs 100% intact on Desktop Steam.
 */
export const Focusable = React.forwardRef<HTMLDivElement, AnyRecord>(
  (props, ref) => {
    const { children, onActivate, onClick, ...rest } = props;
    const handleClick =
      (onClick as React.MouseEventHandler<HTMLDivElement> | undefined) ??
      (onActivate as React.MouseEventHandler<HTMLDivElement> | undefined);
    return (
      <div ref={ref} onClick={handleClick} {...domProps(rest)}>
        {children as React.ReactNode}
      </div>
    );
  },
) as unknown as React.ComponentType<AnyRecord>;
(Focusable as { displayName?: string }).displayName = "Millennium(Focusable)";

export const ButtonItem = lazyComponent("ButtonItem", FallbackButton);
export const ConfirmModal = lazyComponent("ConfirmModal");
export const DialogButton = lazyComponent("DialogButton", FallbackButton);
export const ErrorBoundary = lazyComponent("ErrorBoundary");
export const Field = lazyComponent("Field", FallbackField);
export const Marquee = lazyComponent("Marquee");
export const Menu = lazyComponent("Menu");
export const MenuItem = lazyComponent("MenuItem");
export const ModalRoot = lazyComponent("ModalRoot");
export const PanelSection = lazyComponent("PanelSection");
export const PanelSectionRow = lazyComponent("PanelSectionRow");
export const ProgressBarWithInfo = lazyComponent("ProgressBarWithInfo");
export const SliderField = lazyComponent("SliderField");
export const Spinner = lazyComponent("Spinner", FallbackSpinner);
export const TextField = lazyComponent("TextField", FallbackTextField);
export const Toggle = lazyComponent("Toggle", FallbackToggle);

/**
 * Controlled Dropdown wrapper for Desktop Steam.
 *
 * Steam's legacy Desktop `Dropdown` class ignores `props.selectedOption`
 * updates unless `controlled={true}` is explicitly set. Defaulting
 * `controlled` to `true` keeps LanguageSelector and update pickers in sync
 * with React state.
 */
export const Dropdown = React.forwardRef<unknown, AnyRecord>((props, ref) => {
  const Comp = api().Dropdown as React.ComponentType<AnyRecord> | undefined;
  if (Comp) {
    const merged = {
      ...props,
      controlled: props.controlled ?? true,
      ...(ref != null ? { ref } : {}),
    };
    return React.createElement(Comp, merged);
  }
  return React.createElement(FallbackDropdown, props);
}) as unknown as React.ComponentType<AnyRecord>;
(Dropdown as { displayName?: string }).displayName = "Millennium(Dropdown)";

/**
 * Controlled ToggleField for Millennium Desktop Sidebar.
 *
 * Steam's legacy Desktop `ToggleField` (`DialogToggleField`) caches
 * `props.checked` in internal `this.state.checked` at mount time and ignores
 * subsequent prop updates unless `controlled={true}` is passed. Millennium's
 * own Desktop settings instead compose `<Field>` + Steam's modern controlled
 * `<Toggle value={...} onChange={...} />`, which always reflects `checked`
 * immediately across sync/async updates and matches native Desktop styling.
 */
export const ToggleField = React.forwardRef<unknown, AnyRecord>(
  (props, ref) => {
    const {
      checked,
      onChange,
      disabled,
      label,
      description,
      icon,
      bottomSeparator,
      className,
      indentLevel,
      padding,
      highlightOnFocus,
      tooltip,
      explainer,
    } = props;
    const isChecked = Boolean(checked);
    const isDisabled = Boolean(disabled);
    const handleChange = (next: boolean) => {
      if (!isDisabled) {
        (onChange as ((v: boolean) => void) | undefined)?.(Boolean(next));
      }
    };
    return React.createElement(
      Field,
      {
        label,
        description,
        icon,
        disabled: isDisabled,
        bottomSeparator: bottomSeparator ?? "standard",
        inlineWrap: "keep-inline",
        className,
        indentLevel,
        padding,
        highlightOnFocus,
        tooltip,
        explainer,
      },
      React.createElement(Toggle, {
        ...(ref != null ? { ref } : {}),
        value: isChecked,
        disabled: isDisabled,
        onChange: handleChange,
      }),
    );
  },
) as unknown as React.ComponentType<AnyRecord>;
(ToggleField as { displayName?: string }).displayName =
  "Millennium(ToggleField)";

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

function resolveDesktopModalWindow(): Window {
  const win = window as unknown as {
    PLUGIN_LIST?: { core?: { mainWindow?: Window } };
  };
  return win.PLUGIN_LIST?.core?.mainWindow ?? window;
}

/**
 * Desktop-safe `showModal` wrapper for Millennium v3.
 *
 * Two Desktop-Steam guards:
 * 1. Millennium's `showModal(content, parentWindow, options)` calls `findSP()`
 *    when `parentWindow` is omitted, which looks up GamepadUI's `"root_1_"`
 *    navigation tree and crashes in Desktop Steam with
 *    `TypeError: Cannot read properties of undefined (reading 'Root')`.
 *    Defaulting `parentWindow` to Steam's main Desktop window prevents the crash.
 * 2. Steam Desktop's `ShowLegacyPopupModal` wires `fnOnClose` to invoke the
 *    original `content.props.closeModal` when `handle.Close()` runs. If a
 *    caller passed `closeModal={() => handle?.Close()}`, closing the modal
 *    triggers `handle.Close() → fnOnClose → closeModal() → handle.Close()`
 *    and throws `RangeError: Maximum call stack size exceeded` before confirm
 *    handlers even execute. A shared once-only `closed` latch across both
 *    `content.props.closeModal` and `handle.Close()` makes every modal safe.
 */
export function showModal(
  content: unknown,
  parentWindow?: unknown,
  ...rest: unknown[]
): unknown {
  const fn = api().showModal as ((...a: unknown[]) => unknown) | undefined;
  if (!fn) return undefined;
  let closed = false;
  let guardedContent = content;
  const isElement =
    typeof React.isValidElement === "function"
      ? React.isValidElement(content)
      : Boolean(
          content &&
            typeof content === "object" &&
            "type" in (content as Record<string, unknown>) &&
            "props" in (content as Record<string, unknown>),
        );
  if (isElement) {
    const el = content as React.ReactElement<{
      closeModal?: (...a: unknown[]) => unknown;
    }>;
    const props = el.props;
    if (typeof props?.closeModal === "function") {
      const origCloseModal = props.closeModal;
      const guardedCloseModal = (...args: unknown[]) => {
        if (closed) return;
        closed = true;
        return origCloseModal(...args);
      };
      guardedContent =
        typeof React.cloneElement === "function"
          ? React.cloneElement(el, { closeModal: guardedCloseModal })
          : { ...el, props: { ...props, closeModal: guardedCloseModal } };
    }
  }
  const handle = fn(
    guardedContent,
    parentWindow ?? resolveDesktopModalWindow(),
    ...rest,
  ) as { Close?: () => unknown } | null | undefined;
  if (
    handle &&
    typeof handle === "object" &&
    typeof handle.Close === "function"
  ) {
    const origClose = handle.Close.bind(handle);
    return {
      ...handle,
      Close: () => {
        if (closed) return;
        closed = true;
        return origClose();
      },
    };
  }
  return handle;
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
