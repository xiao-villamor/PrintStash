const TRACKED = [
  ["[data-library-key]", (el) => el.getAttribute("data-library-key")],
  [".library-model-toolbar-wrap", () => "toolbar"],
  ["main h1", () => "title"],
  ["main h2", (el, i) => `heading:${i}`],
  ["main button[aria-expanded]", (el, i) => `disclosure:${i}`],
  ["main [role=status]", (el, i) => `status:${i}`],
  [".library-model-inspector", () => "inspector"],
  ["[role=dialog]", (el, i) => `dialog:${i}`],
];

/** The same list as text, because a page receives no functions. */
export const TRACKED_IN_PAGE = TRACKED.map(([selector, key]) => [selector, key.toString()]);

/** Injected sampler. Runs in the page; records until stop() resolves. */
export function installSampler(tracked) {
  const selectors = tracked.map(([selector, key]) => [selector, new Function(`return (${key})`)()]);
  const main = () => document.querySelector("main");
  const sidebar = () => document.getElementById("collections-pane");
  const effectiveOpacity = (element) => {
    let opacity = 1;
    for (let node = element; node && node !== document.documentElement; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.visibility === "hidden" || style.display === "none") return 0;
      opacity *= Number(style.opacity);
      if (opacity === 0) return 0;
    }
    return opacity;
  };
  const clipped = (element) => {
    let rect = element.getBoundingClientRect();
    let { left, top, right, bottom } = rect;
    for (let node = element.parentElement; node; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (
        style.overflowX !== "visible" ||
        style.overflowY !== "visible" ||
        style.contain.includes("paint")
      ) {
        const clip = node.getBoundingClientRect();
        if (style.overflowX !== "visible") {
          left = Math.max(left, clip.left);
          right = Math.min(right, clip.right);
        }
        if (style.overflowY !== "visible") {
          top = Math.max(top, clip.top);
          bottom = Math.min(bottom, clip.bottom);
        }
      }
    }
    left = Math.max(left, 0);
    top = Math.max(top, 0);
    right = Math.min(right, innerWidth);
    bottom = Math.min(bottom, innerHeight);
    return {
      rect,
      visibleArea: Math.max(0, right - left) * Math.max(0, bottom - top),
      visibleX: rect.width ? Math.max(0, right - left) / rect.width : 1,
    };
  };
  const frames = [];
  const longFrames = [];
  const shifts = [];
  let alive = true;
  const started = performance.now();
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries())
        longFrames.push({
          t: entry.startTime - started,
          duration: entry.duration,
          blocking: entry.blockingDuration,
          scripts: (entry.scripts ?? []).slice(0, 3).map((s) => ({
            source: `${s.sourceFunctionName || "?"} ${String(s.sourceURL).split("/").pop()}:${s.sourceCharPosition}`,
            duration: Math.round(s.duration),
          })),
        });
    }).observe({ type: "long-animation-frame", buffered: false });
  } catch {}
  try {
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries())
        shifts.push({ t: entry.startTime - started, value: entry.value });
    }).observe({ type: "layout-shift", buffered: false });
  } catch {}
  const sample = (now) => {
    if (!alive) return;
    const elements = {};
    const scope = main() ?? document;
    for (const [selector, keyOf] of selectors) {
      const root = selector.startsWith("main") ? document : scope;
      [...root.querySelectorAll(selector)].forEach((element, index) => {
        const key = keyOf(element, index);
        if (!key || elements[key]) return;
        const { rect, visibleArea, visibleX } = clipped(element);
        if (!rect.width && !rect.height) return;
        elements[key] = {
          x: Math.round(rect.left * 10) / 10,
          y: Math.round(rect.top * 10) / 10,
          w: Math.round(rect.width * 10) / 10,
          h: Math.round(rect.height * 10) / 10,
          o: Math.round(effectiveOpacity(element) * 1000) / 1000,
          area: Math.round(visibleArea),
          vx: Math.round(visibleX * 1000) / 1000,
          skeleton: !!element.closest(".library-loading-placeholder"),
          covered: (() => {
            const fill = element.querySelector(".library-card-fill");
            return !!fill && effectiveOpacity(fill) > 0.5;
          })(),
          imageThrough: (() => {
            const fill = element.querySelector(".library-card-fill");
            const image = element.querySelector("[data-library-thumbnail] img");
            if (!fill || !image || effectiveOpacity(fill) <= 0.5) return false;
            if (!(image.complete && image.naturalWidth > 0) || effectiveOpacity(image) <= 0.5)
              return false;
            const preview = fill.querySelector(".library-card-fill-preview");
            const alpha = (color) => {
              const match = color.match(/rgba?\(([^)]+)\)/);
              if (!match) return 1;
              const parts = match[1].split(/[ ,/]+/).filter(Boolean);
              return parts.length > 3 ? Number(parts[3]) : 1;
            };
            return !preview || alpha(getComputedStyle(preview).backgroundColor) < 0.5;
          })(),
          media: (() => {
            const frame = element.querySelector("[data-library-thumbnail]");
            if (!frame) return null;
            const state = frame.getAttribute("data-library-thumbnail");
            if (state === "missing" || state === "failed") return state;
            const image = frame.querySelector("img");
            return image &&
              image.complete &&
              image.naturalWidth > 0 &&
              effectiveOpacity(image) > 0.5
              ? "ready"
              : "pending";
          })(),
        };
      });
    }
    const overflow =
      "paneMoving" in document.documentElement.dataset
        ? []
        : [...document.querySelectorAll("main .library-virtual-row")]
            .filter(
              (row) =>
                row.scrollWidth > row.clientWidth + 2 && row.querySelector("[data-library-key]"),
            )
            .map(
              (row) =>
                `${row.closest("[data-library-renderer]")?.parentElement?.className?.slice(0, 40) ?? "grid"}: content ${row.scrollWidth}px in ${row.clientWidth}px (${row.style.gridTemplateColumns})`,
            );
    frames.push({
      t: now - started,
      elements,
      overflow,
      sidebarWidth: sidebar()?.offsetWidth,
      workspaceLeft: main()?.getBoundingClientRect().left,
      workspaceScroll: main()?.scrollTop,
    });
    requestAnimationFrame(sample);
  };
  requestAnimationFrame(sample);
  window.__motionAudit = {
    started,
    stop: () => {
      alive = false;
      return { frames, longFrames, shifts };
    },
  };
}

/**
 * What must hold once nothing moves: a horizontal clip cuts nothing the user can
 * see, and no grid holds more columns than its width.
 */
export function restFindings(frame) {
  if (!frame) return [];
  const findings = [];
  for (const [key, e] of Object.entries(frame.elements))
    if (key.startsWith("/") || key.startsWith("collection:"))
      if (e.y < 4000 && e.y + e.h > 0 && e.vx > 0 && e.vx < 0.99)
        findings.push({
          kind: "clipped-at-rest",
          t: frame.t,
          detail: `${key} shows ${Math.round(e.vx * 100)}% of its width at ${Math.round(e.x)},${Math.round(e.y)}`,
        });
  for (const detail of frame.overflow) findings.push({ kind: "grid-overflow", t: frame.t, detail });
  return findings;
}
