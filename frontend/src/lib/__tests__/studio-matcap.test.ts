/** The 3D view shades a surface exactly as the generated card thumbnail does. */
import { SRGBColorSpace } from "three";
import { afterEach, describe, expect, it, vi } from "vitest";
import { studioMatcap, studioShade } from "@/lib/studio-matcap";

afterEach(() => vi.restoreAllMocks());

// Reference values from printstash-core's `make_preview_shade` (the thumbnail worker).
const NORMALS = [
  [0, 0, 1],
  [0, 0.866, 0.5],
  [-0.7071, 0, 0.7071],
  [0.6, -0.48, 0.64],
] as const;
const THUMBNAIL = {
  slate: [
    [0.5175, 0.549725, 0.604047],
    [0.641781, 0.679893, 0.744138],
    [0.571221, 0.606456, 0.665854],
    [0.299634, 0.317642, 0.347996],
  ],
  sand: [
    [0.69652, 0.639017, 0.571367],
    [0.818101, 0.751102, 0.67228],
    [0.755438, 0.693149, 0.619867],
    [0.417932, 0.383584, 0.343174],
  ],
} as const;

describe("studioShade", () => {
  it.each(["slate", "sand"] as const)("matches the thumbnail worker for the %s look", (look) => {
    NORMALS.forEach((normal, index) => {
      const shade = studioShade(look, normal);
      shade.forEach((channel, component) =>
        expect(channel).toBeCloseTo(THUMBNAIL[look][index]![component]!, 5),
      );
    });
  });
});

describe("studioMatcap", () => {
  it("writes opaque display colors into a distinct texture for each look and reuses it", () => {
    const createImageData = vi.fn<(width: number, height: number) => ImageData>(
      (width, height) => ({
        data: new Uint8ClampedArray(width * height * 4),
        width,
        height,
        colorSpace: "srgb",
      }),
    );
    const putImageData = vi.fn<(image: ImageData, x: number, y: number) => void>();
    const context: Pick<CanvasRenderingContext2D, "createImageData" | "putImageData"> = {
      createImageData: (size: ImageData | number, height?: number) =>
        size instanceof Object
          ? createImageData(size.width, size.height)
          : createImageData(size, height ?? 0),
      putImageData,
    };
    // SAFETY: studioMatcap only calls createImageData and putImageData on the 2D context.
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      context as CanvasRenderingContext2D,
    );

    const slate = studioMatcap("slate");
    const sand = studioMatcap("sand");
    expect(studioMatcap("slate")).toBe(slate);
    expect(sand).not.toBe(slate);
    expect(slate.colorSpace).toBe(SRGBColorSpace);
    expect(createImageData.mock.calls).toEqual([
      [256, 256],
      [256, 256],
    ]);

    const [slatePixels, sandPixels] = putImageData.mock.calls.map(([image, x, y]) => {
      expect([x, y]).toEqual([0, 0]);
      const center = (128 * image.width + 128) * 4;
      return image.data.slice(center, center + 4);
    });
    for (const [pixels, reference] of [
      [slatePixels, THUMBNAIL.slate[0]],
      [sandPixels, THUMBNAIL.sand[0]],
    ] as const) {
      expect(pixels?.[3]).toBe(255);
      // The central texel lies half a pixel from the exact face-on reference.
      reference.forEach((value, channel) =>
        expect(Math.abs(pixels![channel]! - Math.round(value * 255))).toBeLessThanOrEqual(1),
      );
    }
  });

  it("reports an unavailable canvas for an uncached look", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    expect(() => studioMatcap("sky")).toThrow("studio_matcap_unavailable");
  });
});
