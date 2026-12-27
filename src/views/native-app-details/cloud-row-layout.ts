/**
 * Layout guard for CSS Loader themes that float Steam's `CloudStatusRow`
 * beside `AppButtons` (e.g. Clean Gameview's `steamcloud.css`).
 *
 * Those themes hardcode `position: absolute; right: <N>px` assuming Steam's
 * stock two-button `AppButtons` (controller + gear). Unifideck appends an
 * Uninstall icon button inside `AppButtons`, widening it leftward into the
 * floating cloud icon — and on tracked native Steam games with Steam Cloud,
 * a second floating cloud row would stack directly on top of Steam's own.
 *
 * Measuring the live rects and shifting `right` just enough to clear both
 * `AppButtons` and any preceding floating `CloudStatusRow` fixes the overlap
 * for every theme while leaving normal-flow rows (vanilla Steam) untouched.
 */

import { attachFloatingCloudNavigation } from "./cloud-row-nav";

const ICON_GAP_PX = 10;

export interface FloatingCloudSelectors {
  appButtonsSel: string;
  actionButtonSel?: string;
  cloudRowSel: string;
  menuBtnSel: string;
  statusAndStatsSel?: string;
}

/**
 * Shift an absolutely/fixed-positioned cloud status row leftward when it
 * overlaps the sibling `AppButtons` row or an earlier floating cloud row,
 * and reserve trailing space inside `StatusAndStats` so stat labels never
 * render underneath the floating cloud icon.
 */
export function adjustFloatingCloudRowPosition(
  el: HTMLElement,
  selectors: FloatingCloudSelectors,
): void {
  const view = el.ownerDocument.defaultView;
  const parent = el.parentElement;
  if (!view || !parent) return;

  const statsEl = selectors.statusAndStatsSel
    ? parent.querySelector<HTMLElement>(selectors.statusAndStatsSel)
    : null;

  // Clear our previous inline overrides before measuring so repeated runs
  // (resizes, Uninstall mounting/unmounting, theme toggles) stay idempotent.
  el.style.removeProperty("right");
  statsEl?.style.removeProperty("padding-inline-end");
  const cs = view.getComputedStyle(el);
  if (cs.position !== "absolute" && cs.position !== "fixed") return;

  const baseRight = Number.parseFloat(cs.right);
  if (!Number.isFinite(baseRight)) return;

  const elRect = el.getBoundingClientRect();
  if (elRect.width <= 0 || elRect.height <= 0) return;

  let maxRight = Number.POSITIVE_INFINITY;
  const avoid = (rect: DOMRect, gap: number): void => {
    if (rect.width <= 0 || rect.height <= 0) return;
    if (rect.bottom <= elRect.top || rect.top >= elRect.bottom) return;
    maxRight = Math.min(maxRight, rect.left - gap);
  };

  const appBtns = selectors.appButtonsSel
    ? parent.querySelector<HTMLElement>(selectors.appButtonsSel)
    : null;
  if (appBtns) {
    avoid(appBtns.getBoundingClientRect(), 0);
    if (selectors.menuBtnSel) {
      for (const btn of Array.from(
        appBtns.querySelectorAll<HTMLElement>(selectors.menuBtnSel),
      )) {
        avoid(btn.getBoundingClientRect(), ICON_GAP_PX);
      }
    }
    // Also clear any non-MenuButton focusable buttons inside AppButtons (e.g.
    // Steam's Controller wrapper or our Uninstall button) so the cloud icon
    // keeps a full 10px gap from whichever button sits leftmost.
    for (const child of Array.from(
      appBtns.querySelectorAll<HTMLElement>(
        "[data-unifideck-uninstall], .Focusable, button",
      ),
    )) {
      avoid(child.getBoundingClientRect(), ICON_GAP_PX);
    }
  }

  if (selectors.cloudRowSel) {
    for (const sib of Array.from(
      parent.querySelectorAll<HTMLElement>(selectors.cloudRowSel),
    )) {
      if (sib === el) break;
      avoid(sib.getBoundingClientRect(), ICON_GAP_PX);
    }
  }

  const shift = Number.isFinite(maxRight)
    ? Math.max(0, Math.ceil(elRect.right - maxRight))
    : 0;
  if (shift > 0) {
    el.style.setProperty("right", `${baseRight + shift}px`, "important");
  }

  if (statsEl) {
    const statsRect = statsEl.getBoundingClientRect();
    const finalCloudLeft = elRect.left - shift;
    if (
      statsRect.width > 0 &&
      statsRect.height > 0 &&
      statsRect.bottom > elRect.top &&
      statsRect.top < elRect.bottom
    ) {
      const overlap = Math.ceil(
        statsRect.right - (finalCloudLeft - ICON_GAP_PX),
      );
      if (overlap > 0) {
        statsEl.style.setProperty(
          "padding-inline-end",
          `${overlap}px`,
          "important",
        );
      }
    }
  }
}

/**
 * Observe `el`, its parent, and sibling `AppButtons` so the cloud icon stays
 * clear whenever buttons mount/unmount or the viewport resizes.
 */
export function observeFloatingCloudRow(
  el: HTMLElement,
  selectors: FloatingCloudSelectors,
): () => void {
  const run = (): void => adjustFloatingCloudRowPosition(el, selectors);
  run();

  const view = el.ownerDocument.defaultView;
  const parent = el.parentElement;
  if (!view || !parent) return () => {};

  let raf = view.requestAnimationFrame(run);
  const schedule = (): void => {
    view.cancelAnimationFrame(raf);
    raf = view.requestAnimationFrame(run);
  };

  const appBtns = selectors.appButtonsSel
    ? parent.querySelector<HTMLElement>(selectors.appButtonsSel)
    : null;
  const statsEl = selectors.statusAndStatsSel
    ? parent.querySelector<HTMLElement>(selectors.statusAndStatsSel)
    : null;

  const ro =
    typeof view.ResizeObserver === "function"
      ? new view.ResizeObserver(schedule)
      : null;
  ro?.observe(el);
  ro?.observe(parent);
  if (appBtns) ro?.observe(appBtns);
  if (statsEl) ro?.observe(statsEl);

  const mo =
    typeof view.MutationObserver === "function"
      ? new view.MutationObserver(schedule)
      : null;
  mo?.observe(appBtns ?? parent, { childList: true, subtree: true });

  const detachNav = attachFloatingCloudNavigation(el, {
    appButtonsSel: selectors.appButtonsSel,
    actionButtonSel: selectors.actionButtonSel ?? "",
    cloudRowSel: selectors.cloudRowSel,
    menuBtnSel: selectors.menuBtnSel,
  });

  return () => {
    detachNav();
    view.cancelAnimationFrame(raf);
    ro?.disconnect();
    mo?.disconnect();
    el.style.removeProperty("right");
    statsEl?.style.removeProperty("padding-inline-end");
  };
}

/**
 * Custom Steam `fnScrollIntoViewHandler` for `CloudStatusRow`.
 *
 * When a CSS Loader theme (such as Clean Gameview) floats `CloudStatusRow`
 * inline with the play bar (`position: absolute | fixed`), the element still
 * sits as a sibling *after* `PlaySection` in the DOM. Steam's default
 * `ScrollIntoView` therefore scrolls the game-details container down to the
 * body section (~430px), pushing the hero and play bar off the top of the
 * screen and stranding the focused cloud ring on the top status bar.
 *
 * Returning `true` suppresses Steam's default scroll while keeping the
 * scroll container at `top = 0`; normal-flow rows in vanilla Steam return
 * `false` so Steam scrolls natively.
 */
export function handleFloatingCloudScrollIntoView(
  el: HTMLElement | null,
): boolean {
  if (!el) return false;
  const view = el.ownerDocument.defaultView;
  if (!view) return false;
  const pos = view.getComputedStyle(el).position;
  if (pos !== "absolute" && pos !== "fixed") return false;
  let cur: HTMLElement | null = el.parentElement;
  while (cur) {
    const ovY = view.getComputedStyle(cur).overflowY;
    const scrollable = ovY === "auto" || ovY === "scroll" || ovY === "overlay";
    if (scrollable && cur.scrollHeight > cur.clientHeight + 2) {
      if (cur.scrollTop > 0) {
        cur.scrollTo?.({ top: 0, behavior: "smooth" });
      }
      break;
    }
    cur = cur.parentElement;
  }
  return true;
}
