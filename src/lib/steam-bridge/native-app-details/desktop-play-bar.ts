import { reportSurface } from "../steam-modules/health";

interface Fiber {
  memoizedProps?: Record<string, unknown>;
  return?: Fiber;
  stateNode?: unknown;
}

// Desktop and GamepadUI can export different class maps. The desktop
// stats component receives onSeek directly from the play bar.
function isStats(node: HTMLElement, className?: string) {
  if (className && node.classList.contains(className)) return true;
  if (/StatusAndStats|GameStatsSection/.test(node.className)) return true;
  const key = Object.keys(node).find((k) => k.startsWith("__reactFiber$"));
  if (!key) return false;
  let fiber: Fiber | undefined = (node as unknown as Record<string, Fiber>)[
    key
  ];
  while (fiber && fiber.stateNode !== node.parentElement) {
    if (fiber.memoizedProps && "onSeek" in fiber.memoizedProps) return true;
    fiber = fiber.return;
  }
  return false;
}

// Only hide the original stats next to our replacement. Leave unfamiliar rows intact.
export function hideDesktopStats(end: HTMLElement, className?: string) {
  // Steam wraps the action button in one or more containers.
  let anchor: HTMLElement | null = end;
  for (let i = 0; i < 4 && anchor && !anchor.nextElementSibling; i++)
    anchor = anchor.parentElement;
  const stats = anchor?.nextElementSibling as HTMLElement | null;
  if (!stats || !isStats(stats, className)) {
    reportSurface("desktop-play-bar", "degraded", {
      detail: "desktop stats: " + stats?.className,
      cost: "duplicate stats suppression",
    });
    return;
  }
  const display = stats.style.getPropertyValue("display");
  const priority = stats.style.getPropertyPriority("display");
  stats.style.setProperty("display", "none", "important");
  reportSurface("desktop-play-bar", "ok");
  return () => {
    stats.style.setProperty("display", display, priority);
  };
}
