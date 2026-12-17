import { useMemo, useSyncExternalStore } from "react";

const HEX = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;

/**
 * The resolved hex of a colour role, for a renderer that cannot read CSS
 * (three.js materials, the toolpath worker). Every such role resolves to a
 * Tierra primitive in globals.css; anything else is a stylesheet bug, so it
 * throws rather than painting a guess.
 */
export function readColorToken(name: `--${string}`): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  if (!HEX.test(value)) throw new Error(`Colour token ${name} is not a hex colour: "${value}"`);
  // CSS minification can shorten #rrggbb to #rgb. The toolpath worker and
  // the 3D scene share the same six-digit representation in both builds.
  if (value.length === 4) {
    const [, r, g, b] = value;
    return `#${r}${r}${g}${g}${b}${b}`;
  }
  return value;
}

/** The page theme is the `dark` class on <html>, whoever sets it. */
function subscribeTheme(onChange: () => void) {
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  return () => observer.disconnect();
}

function isDarkTheme() {
  return document.documentElement.classList.contains("dark");
}

/** The 3D scene roles, read again whenever the page theme flips. */
export function useSceneColors() {
  const dark = useSyncExternalStore(subscribeTheme, isDarkTheme, () => false);
  return useMemo(
    () => ({
      dark,
      overlay: readColorToken("--scene-overlay"),
      bed: readColorToken("--scene-bed"),
      grid: readColorToken("--scene-grid"),
      gridMajor: readColorToken("--scene-grid-major"),
      travel: readColorToken("--scene-travel"),
      lightSky: readColorToken("--scene-light-sky"),
      lightGround: readColorToken("--scene-light-ground"),
    }),
    [dark],
  );
}

/** The toolpath's height ramp, low to high, for a G-code without slicer features. */
export function readHeightRamp(): readonly [low: string, high: string] {
  return [readColorToken("--scene-height-low"), readColorToken("--scene-height-high")];
}
