/**
 * Horizontal gamepad navigation bridge for floating `CloudStatusRow` themes.
 *
 * When a CSS Loader theme (such as Clean Gameview) floats `CloudStatusRow`
 * with `position: absolute` directly beside `AppButtons`, the visual order is:
 *
 *   [ Play ]  ...  [ Cloud ] [ Controller ] [ Gear ] [ Uninstall ]
 *
 * Steam's GamepadNavTree still sees `CloudStatusRow` as a vertical sibling
 * below `PlaySection`, so pressing Left from Controller jumps straight over
 * Cloud to Play (forcing users to press Down from Controller to reach Cloud).
 *
 * This bridge listens in capture phase for Steam's `vgp_ondirection` event
 * on the common ancestor ONLY while the cloud row is floating inline with
 * `AppButtons`, routing Left/Right cleanly through:
 *
 *   Play  ◄──►  Cloud  ◄──►  Controller
 *
 * Vanilla Steam (non-floating `CloudStatusRow` below the play bar) is
 * untouched — Up/Down continues working natively.
 */

const DIR_LEFT = 11;
const DIR_RIGHT = 12;
const VGP_DIRECTION_EVENT = "vgp_ondirection";

export interface FloatingCloudNavSelectors {
  appButtonsSel: string;
  actionButtonSel: string;
  cloudRowSel: string;
  menuBtnSel: string;
}

interface SteamNavNode {
  Element?: Element | null;
  BTakeFocus: (reason?: number) => boolean;
}

interface FiberLike {
  return?: FiberLike | null;
  memoizedState?: HookLike | null;
}

interface HookLike {
  memoizedState?: unknown;
  next?: HookLike | null;
}

function hasVisibleRect(el: HTMLElement): DOMRect | null {
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0 ? rect : null;
}

function rectsOverlapVertically(a: DOMRect, b: DOMRect): boolean {
  return a.bottom > b.top && a.top < b.bottom;
}

/** True when `el` is floated inline with `appBtns` (e.g. Clean Gameview). */
export function isFloatingCloudInline(
  el: HTMLElement,
  appBtns: HTMLElement | null,
): boolean {
  if (!appBtns) return false;
  if (!el.classList.contains("Focusable")) return false;
  const view = el.ownerDocument.defaultView;
  if (!view) return false;
  const pos = view.getComputedStyle(el).position;
  if (pos !== "absolute" && pos !== "fixed") return false;
  const elRect = hasVisibleRect(el);
  const btnsRect = hasVisibleRect(appBtns);
  return (
    elRect !== null &&
    btnsRect !== null &&
    rectsOverlapVertically(elRect, btnsRect)
  );
}

function findSteamNavNode(el: HTMLElement): SteamNavNode | null {
  const fiberKey = Object.keys(el).find((k) => k.startsWith("__reactFiber$"));
  if (!fiberKey) return null;
  let fiber = (el as unknown as Record<string, unknown>)[
    fiberKey
  ] as FiberLike | null;
  let fallback: SteamNavNode | null = null;
  for (
    let depth = 0;
    depth < 8 && fiber;
    depth++, fiber = fiber.return ?? null
  ) {
    let hook = fiber.memoizedState ?? null;
    for (let i = 0; i < 16 && hook; i++, hook = hook.next ?? null) {
      const val = hook.memoizedState as
        | { current?: unknown; BTakeFocus?: unknown; Element?: unknown }
        | null
        | undefined;
      const candidate = (
        val && typeof val === "object" ? val.current ?? val : null
      ) as Partial<SteamNavNode> | null;
      if (candidate && typeof candidate.BTakeFocus === "function") {
        if (candidate.Element === el) return candidate as SteamNavNode;
        if (!fallback && candidate.Element?.contains(el)) {
          fallback = candidate as SteamNavNode;
        }
      }
    }
  }
  return fallback;
}

function takeSteamFocus(el: HTMLElement): boolean {
  const navNode = findSteamNavNode(el);
  if (navNode) return navNode.BTakeFocus(0);
  el.focus?.();
  return true;
}

function leafFocusables(root: HTMLElement): HTMLElement[] {
  const candidates = Array.from(
    root.querySelectorAll<HTMLElement>(".Focusable, button"),
  ).filter((node) => hasVisibleRect(node) !== null);
  return candidates.filter(
    (node) =>
      !candidates.some((other) => other !== node && node.contains(other)),
  );
}

function leftmostAppButton(
  appBtns: HTMLElement,
  menuBtnSel: string,
): HTMLElement | null {
  const seen = new Set<HTMLElement>();
  const items: HTMLElement[] = [];
  if (menuBtnSel) {
    for (const n of Array.from(
      appBtns.querySelectorAll<HTMLElement>(menuBtnSel),
    )) {
      if (hasVisibleRect(n) !== null && !seen.has(n)) {
        seen.add(n);
        items.push(n);
      }
    }
  }
  for (const n of leafFocusables(appBtns)) {
    if (!seen.has(n)) {
      seen.add(n);
      items.push(n);
    }
  }
  let best: HTMLElement | null = null;
  let bestX = Number.POSITIVE_INFINITY;
  for (const item of items) {
    const x = item.getBoundingClientRect().left;
    if (x < bestX) {
      bestX = x;
      best = item;
    }
  }
  return best;
}

function rightmostActionButton(
  parent: HTMLElement,
  actionButtonSel: string,
  cloudLeft: number,
): HTMLElement | null {
  const panel = actionButtonSel
    ? parent.querySelector<HTMLElement>(actionButtonSel)
    : null;
  if (!panel) return null;
  const items = leafFocusables(panel);
  let best: HTMLElement | null = null;
  let bestRight = Number.NEGATIVE_INFINITY;
  for (const item of items) {
    const rect = item.getBoundingClientRect();
    if (rect.right <= cloudLeft + 4 && rect.right > bestRight) {
      bestRight = rect.right;
      best = item;
    }
  }
  return best;
}

function sortedFloatingClouds(
  parent: HTMLElement,
  cloudRowSel: string,
  appBtns: HTMLElement,
  selfEl: HTMLElement,
): HTMLElement[] {
  const nodes = cloudRowSel
    ? Array.from(parent.querySelectorAll<HTMLElement>(cloudRowSel))
    : [selfEl];
  if (!nodes.includes(selfEl)) nodes.push(selfEl);
  return nodes
    .filter((n) => isFloatingCloudInline(n, appBtns))
    .sort(
      (a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left,
    );
}

function matchesTarget(node: HTMLElement | null, target: HTMLElement): boolean {
  return node !== null && (node === target || node.contains(target));
}

/**
 * Resolve the next horizontal focus target for a floating cloud row event,
 * or `null` if Steam's default navigation should handle the press.
 */
export function resolveFloatingCloudNavTarget(
  el: HTMLElement,
  target: HTMLElement,
  button: number,
  selectors: FloatingCloudNavSelectors,
): HTMLElement | null {
  if (button !== DIR_LEFT && button !== DIR_RIGHT) return null;
  const parent = el.parentElement;
  if (!parent) return null;
  const appBtns = selectors.appButtonsSel
    ? parent.querySelector<HTMLElement>(selectors.appButtonsSel)
    : null;
  if (!appBtns || !isFloatingCloudInline(el, appBtns)) return null;

  const clouds = sortedFloatingClouds(
    parent,
    selectors.cloudRowSel,
    appBtns,
    el,
  );
  const idx = clouds.indexOf(el);
  if (idx < 0) return null;

  const controllerBtn = leftmostAppButton(appBtns, selectors.menuBtnSel);
  const playBtn = rightmostActionButton(
    parent,
    selectors.actionButtonSel,
    clouds[0].getBoundingClientRect().left,
  );
  const leftNeighbor = idx > 0 ? clouds[idx - 1] : playBtn;
  const rightNeighbor =
    idx < clouds.length - 1 ? clouds[idx + 1] : controllerBtn;

  if (button === DIR_LEFT) {
    if (idx === clouds.length - 1 && matchesTarget(controllerBtn, target)) {
      return el;
    }
    if (matchesTarget(el, target)) return leftNeighbor;
    return null;
  }

  // DIR_RIGHT
  if (idx === 0 && matchesTarget(playBtn, target)) return el;
  if (matchesTarget(el, target)) return rightNeighbor;
  return null;
}

/**
 * Attach capture-phase `vgp_ondirection` interception on `el.parentElement`
 * so Left/Right step naturally between Play ◄► Cloud ◄► Controller whenever
 * a theme floats the cloud icon into the play bar.
 */
export function attachFloatingCloudNavigation(
  el: HTMLElement,
  selectors: FloatingCloudNavSelectors,
): () => void {
  const parent = el.parentElement;
  if (!parent) return () => {};

  const onDirection = (evt: Event): void => {
    const detail = (evt as CustomEvent<{ button?: number }>).detail;
    const button = detail?.button;
    const target = evt.target as HTMLElement | null;
    if (typeof button !== "number" || !target) return;

    const next = resolveFloatingCloudNavTarget(el, target, button, selectors);
    if (!next) return;
    if (takeSteamFocus(next)) {
      evt.stopPropagation();
      evt.preventDefault();
    }
  };

  parent.addEventListener(VGP_DIRECTION_EVENT, onDirection, true);
  return () => {
    parent.removeEventListener(VGP_DIRECTION_EVENT, onDirection, true);
  };
}
