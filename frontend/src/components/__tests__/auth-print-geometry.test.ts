/** The sign-in print keeps holes clear and follows a continuous toolpath. */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  buildInfill,
  resamplePath,
  smoothContour,
  type Point,
} from "@/components/auth-print-geometry";

const square: Point[] = [
  [0, 0],
  [44, 0],
  [44, 44],
  [0, 44],
  [0, 0],
];

describe("sign-in print geometry", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("resamples an open path without moving its ends", () => {
    const path = resamplePath([
      [0, 0],
      [3, 0],
      [3, 3],
    ]);

    expect(path.points).toEqual([
      [0, 0],
      [1.5, 0],
      [3, 0],
      [3, 1.5],
      [3, 3],
    ]);
    expect(path.lengths).toEqual([0, 1.5, 3, 4.5, 6]);
  });

  it("rounds the corners of a closed toolpath", () => {
    const path = smoothContour(square);

    expect(path.points[0]).toEqual(path.points.at(-1));
    expect(path.points).not.toContainEqual([44, 44]);
    expect(path.lengths.at(-1)).toBeLessThan(176);
    expect(path.lengths.at(-1)).toBeGreaterThan(165);
  });

  it("lays alternating inset rows around a hole", () => {
    const hole: Point[] = [
      [15, 15],
      [29, 15],
      [29, 29],
      [15, 29],
      [15, 15],
    ];
    const spans = buildInfill([square, hole]);

    expect(spans).toEqual([
      [
        [3, 11],
        [41, 11],
      ],
      [
        [41, 22],
        [32, 22],
      ],
      [
        [12, 22],
        [3, 22],
      ],
      [
        [3, 33],
        [41, 33],
      ],
    ]);
    expect(buildInfill([])).toEqual([]);
  });

  it("traces the ring boundaries in a raster with a faint pixel", async () => {
    vi.resetModules();
    const { buildPrintFootprint } = await import("@/components/auth-print-geometry");
    const size = 192;
    const data = new Uint8ClampedArray(size * size * 4);
    for (let y = 16; y < 32; y += 1) {
      for (let x = 16; x < 32; x += 1) {
        if (x >= 20 && x < 28 && y >= 20 && y < 28) continue;
        data[(y * size + x) * 4 + 3] = 255;
      }
    }
    data[(8 * size + 8) * 4 + 3] = 127;
    vi.stubGlobal("Path2D", class {});
    const getImageData = vi.fn<() => ImageData>(() => ({
      data,
      width: size,
      height: size,
      colorSpace: "srgb",
    }));
    const context: Pick<CanvasRenderingContext2D, "fill" | "scale" | "getImageData"> = {
      fill: () => {},
      scale: () => {},
      getImageData,
    };
    // SAFETY: Rasterization uses only these three canvas methods in this test.
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      context as CanvasRenderingContext2D,
    );

    const work = buildPrintFootprint();
    let slice = work.next();
    let yields = 0;
    while (!slice.done) {
      yields += 1;
      slice = work.next();
    }

    expect(yields).toBeGreaterThan(1);
    expect(slice.value).toHaveLength(2);
    for (const contour of slice.value ?? []) {
      expect(contour[0]).toEqual(contour.at(-1));
    }
    expect(buildPrintFootprint().next()).toEqual({ value: slice.value, done: true });
    expect(getImageData).toHaveBeenCalledOnce();
  });
});
