import { useMemo, useSyncExternalStore } from "react";

const HEX = /^#[0-9a-f]{6}$/i;
const SHORT_HEX = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/i;

/**
 * An opaque CSS colour as `#rrggbb`, or null. A custom property keeps the text
 * the stylesheet gave it, and the production build minifies that text: an
 * authored six-digit white arrives as three digits and pure red as `red`. Hex forms are
 * read directly; anything else goes through the browser's own colour parser,
 * which reports an opaque colour as six-digit hex.
 */
function opaqueHex(value: string): string | null {
  if (HEX.test(value)) return value.toLowerCase();
  const short = SHORT_HEX.exec(value);
  if (short)
    return `#${short[1]}${short[1]}${short[2]}${short[2]}${short[3]}${short[3]}`.toLowerCase();
  const context = document.createElement("canvas").getContext("2d");
  if (!context) return null;
  // A value the parser rejects leaves the previous style, so try two seeds:
  // only a colour it accepted reads back the same after both.
  const parsed = ["black", "white"].map((seed) => {
    context.fillStyle = seed;
    context.fillStyle = value;
    return String(context.fillStyle);
  });
  return parsed[0] === parsed[1] && HEX.test(parsed[0]) ? parsed[0].toLowerCase() : null;
}

/**
 * The resolved hex of a colour role, for a renderer that cannot read CSS
 * (three.js materials, the toolpath worker). Every such role resolves to an
 * opaque Tierra primitive in globals.css; anything else is a stylesheet bug,
 * so it throws rather than painting a guess.
 */
export function readColorToken(name: `--${string}`): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const hex = value === "" ? null : opaqueHex(value);
  if (hex === null) throw new Error(`Colour token ${name} is not a hex colour: "${value}"`);
  return hex;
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

export function useDarkTheme() {
  return useSyncExternalStore(subscribeTheme, isDarkTheme, () => false);
}

/** The 3D scene roles, read again whenever the page theme flips. */
export function useSceneColors() {
  const dark = useDarkTheme();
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

/** The geometry comparison's colours, read again whenever the page theme flips. */
export function useDeviationColors() {
  const dark = useDarkTheme();
  return useMemo(
    () => ({
      dark,
      same: readColorToken("--scene-deviation-same"),
      added: readColorToken("--scene-deviation-added"),
      removed: readColorToken("--scene-deviation-removed"),
      overlay: readColorToken("--scene-overlay"),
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
