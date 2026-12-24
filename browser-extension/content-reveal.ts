/**
 * The app's stationary section handoff (DESIGN.md → Motion): content commits at
 * its natural size and fades from the entry opacity over the library timing.
 * An interrupted reveal continues from the opacity on screen. Reduced motion
 * shows the content at once.
 */
export function revealContent(element: HTMLElement) {
  const view = element.ownerDocument.defaultView;
  if (!view || typeof element.animate !== "function") return;
  if (view.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
  for (let outer = element.parentElement; outer; outer = outer.parentElement)
    if (reveals(outer).length) return;
  const tokens = view.getComputedStyle(element.ownerDocument.documentElement);
  const duration = parseMilliseconds(tokens.getPropertyValue("--duration-library-enter"));
  const entry = Number.parseFloat(tokens.getPropertyValue("--opacity-content-enter"));
  const easing = tokens.getPropertyValue("--ease-library-enter").trim();
  if (duration === null || !Number.isFinite(entry) || !easing) return;
  const visible = Number.parseFloat(view.getComputedStyle(element).opacity);
  // At 99% the previous reveal has finished for the eye; start a fresh one.
  const from = Number.isFinite(visible) && visible < 0.99 ? visible : entry;
  for (const running of reveals(element, { subtree: true })) running.cancel();
  const animation = element.animate([{ opacity: from }, { opacity: 1 }], { duration, easing });
  animation.id = REVEAL;
}

const REVEAL = "printstash-content-reveal";

function reveals(element: HTMLElement, options?: GetAnimationsOptions): Animation[] {
  return (element.getAnimations?.(options) ?? []).filter((running) => running.id === REVEAL);
}

function parseMilliseconds(value: string): number | null {
  // The production CSS minifier rewrites 240ms as .24s.
  const match = /^\s*(\d*\.?\d+)(ms|s)\s*$/.exec(value);
  if (!match) return null;
  return Number(match[1]) * (match[2] === "s" ? 1000 : 1);
}
