/*
 * Renderers that cannot read CSS (three.js, the toolpath worker) take their
 * colours from the palette roles through this reader. A role that does not
 * resolve to a hex is a stylesheet bug and must fail loudly, and a theme flip
 * must reach a scene that is already open.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { readColorToken, readHeightRamp, useSceneColors } from "@/lib/theme-tokens";

const root = document.documentElement;
const SCENE = {
  "--scene-overlay": "#2d7eac",
  "--scene-bed": "#2d7eac",
  "--scene-grid": "#a1a1a1",
  "--scene-grid-major": "#737373",
  "--scene-travel": "#737373",
  "--scene-light-sky": "#ffffff",
  "--scene-light-ground": "#737373",
};

beforeEach(() => {
  for (const [name, value] of Object.entries(SCENE)) root.style.setProperty(name, value);
});

afterEach(() => {
  root.removeAttribute("style");
  root.classList.remove("dark");
});

describe("readColorToken", () => {
  it("returns the hex a role resolves to", () => {
    root.style.setProperty("--chart-1", " #4682b8 ");
    expect(readColorToken("--chart-1")).toBe("#4682b8");
  });

  it("expands shorthand hex colours from minified scene styles", () => {
    root.style.setProperty("--scene-light-sky", "#fff");
    root.style.setProperty("--scene-height-low", " #0aC ");
    root.style.setProperty("--scene-height-high", "#add0e8");
    expect(readColorToken("--scene-light-sky")).toBe("#ffffff");
    expect(readHeightRamp()).toEqual(["#00aaCC", "#add0e8"]);
  });

  it("rejects hex colours with an alpha channel", () => {
    root.style.setProperty("--scene-grid", "#fff8");
    expect(() => readColorToken("--scene-grid")).toThrow("not a hex colour");
  });

  it("throws for a role that is missing or not a hex colour", () => {
    expect(() => readColorToken("--not-a-role")).toThrow("--not-a-role");
    root.style.setProperty("--chart-1", "color-mix(in srgb, red 10%, transparent)");
    expect(() => readColorToken("--chart-1")).toThrow("not a hex colour");
  });

  it("reads the toolpath height ramp low to high", () => {
    root.style.setProperty("--scene-height-low", "#114d6d");
    root.style.setProperty("--scene-height-high", "#add0e8");
    expect(readHeightRamp()).toEqual(["#114d6d", "#add0e8"]);
  });
});

describe("useSceneColors", () => {
  it("rereads the scene roles when the theme flips", async () => {
    const { result, unmount } = renderHook(() => useSceneColors());
    expect(result.current).toMatchObject({ dark: false, grid: "#a1a1a1", overlay: "#2d7eac" });

    root.style.setProperty("--scene-grid", "#404040");
    await act(async () => {
      root.classList.add("dark");
    });

    expect(result.current).toMatchObject({ dark: true, grid: "#404040" });
    // Unmount before teardown strips the roles: a flip seen afterwards would
    // reread roles that no longer exist and throw outside the test.
    unmount();
  });
});
