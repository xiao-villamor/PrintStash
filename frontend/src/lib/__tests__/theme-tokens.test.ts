/*
 * Renderers that cannot read CSS (three.js, the toolpath worker) take their
 * colours from the palette roles through this reader. A role that does not
 * resolve to a hex is a stylesheet bug and must fail loudly, and a theme flip
 * must reach a scene that is already open.
 */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  readColorToken,
  readHeightRamp,
  useDeviationColors,
  useSceneColors,
} from "@/lib/theme-tokens";

const root = document.documentElement;
const SCENE = {
  "--scene-overlay": "#2d7eac",
  "--scene-bed": "#2d7eac",
  "--scene-grid": "#a1a1a1",
  "--scene-grid-major": "#737373",
  "--scene-travel": "#737373",
  "--scene-light-sky": "#ffffff",
  "--scene-light-ground": "#737373",
  "--scene-deviation-same": "#d4d4d4",
  "--scene-deviation-added": "#a4742d",
  "--scene-deviation-removed": "#2d7eac",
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

  it("reports a hex colour in lower case", () => {
    root.style.setProperty("--chart-1", "#4682B8");
    expect(readColorToken("--chart-1")).toBe("#4682b8");
  });

  // The production stylesheet is minified: `#ff0000` reaches the page as `red`.
  // Every scene failed to open when the reader saw it.
  it("resolves a named colour through the browser's colour parser", () => {
    // A 2D context keeps its previous style when it rejects a value and reports
    // an accepted opaque colour as six-digit hex. Only these names are known here.
    const named = new Map([
      ["red", "#ff0000"],
      ["black", "#000000"],
      ["white", "#ffffff"],
    ]);
    let style = "#000000";
    const parser: Pick<CanvasRenderingContext2D, "fillStyle"> = {
      get fillStyle() {
        return style;
      },
      set fillStyle(value) {
        const text = String(value);
        if (named.has(text)) style = named.get(text)!;
        else if (/^#[0-9a-f]{6}$/i.test(text)) style = text;
      },
    };
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
      // SAFETY: readColorToken only assigns and reads `fillStyle` on the context.
      () => parser as CanvasRenderingContext2D,
    );
    try {
      root.style.setProperty("--chart-1", "red");
      expect(readColorToken("--chart-1")).toBe("#ff0000");
      root.style.setProperty("--chart-1", "notacolour");
      expect(() => readColorToken("--chart-1")).toThrow("not a hex colour");
    } finally {
      getContext.mockRestore();
    }
  });

  it("expands shorthand hex colours from minified scene styles", () => {
    root.style.setProperty("--scene-light-sky", "#fff");
    root.style.setProperty("--scene-height-low", " #0aC ");
    root.style.setProperty("--scene-height-high", "#add0e8");
    expect(readColorToken("--scene-light-sky")).toBe("#ffffff");
    expect(readHeightRamp()).toEqual(["#00aacc", "#add0e8"]);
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

describe("useDeviationColors", () => {
  it("rereads the deviation roles when the theme flips", async () => {
    const { result, unmount } = renderHook(() => useDeviationColors());
    expect(result.current).toMatchObject({
      dark: false,
      same: "#d4d4d4",
      added: "#a4742d",
      removed: "#2d7eac",
    });

    root.style.setProperty("--scene-deviation-same", "#8f8f8f");
    await act(async () => {
      root.classList.add("dark");
    });

    expect(result.current).toMatchObject({ dark: true, same: "#8f8f8f" });
    unmount();
  });
});
