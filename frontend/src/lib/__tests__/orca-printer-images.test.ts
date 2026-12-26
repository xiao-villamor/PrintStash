/*
 * Every curated printer model has artwork, and custom models fall back locally.
 *
 * The covers come from OrcaSlicer's catalog, so a model in our curated list with
 * no matching image renders an empty card in the fleet view — which reads as a
 * failed load rather than as a gap in a mapping. The local fallback is what keeps
 * a user's custom printer from looking broken next to the recognised ones.
 */
// @vitest-environment node

import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";
import genericPrinter from "@/assets/generic-printer.webp";
import { printerArtwork } from "@/lib/orca-printer-images";
import { PRINTER_MODEL_OPTIONS } from "@/lib/printer-providers";

const LARGEST_CSS_PIXELS = 232;
const HAS_ALPHA = 0x10;

describe("printerArtwork", () => {
  it("has artwork for every curated model", () => {
    const withoutArtwork = PRINTER_MODEL_OPTIONS.filter(
      (model) => printerArtwork(model).source !== "orca",
    );
    expect(withoutArtwork).toEqual([]);
  });

  it("maps a known model to its OrcaSlicer cover", () => {
    const artwork = printerArtwork("Bambu Lab X1 Carbon");
    expect(artwork.source).toBe("orca");
    expect(artwork.imageUrl).toContain(
      "OrcaSlicer/main/resources/profiles/BBL/Bambu%20Lab%20X1%20Carbon_cover.png",
    );
  });

  it("maps the UltiMaker S5 to its OrcaSlicer cover", () => {
    expect(printerArtwork("UltiMaker S5").imageUrl).toContain(
      "OrcaSlicer/main/resources/profiles/UltiMaker/UltiMaker%20S5_cover.png",
    );
  });

  it.each(["Homebrew CoreXY", "UltiMaker 3", "UltiMaker 3 Extended", "Raise3D Pro2"])(
    "uses local artwork for custom model %s",
    (model) => {
      expect(printerArtwork(model)).toEqual({
        imageUrl: genericPrinter,
        sourceUrl: "https://github.com/SoftFever/OrcaSlicer",
        source: "fallback",
      });
    },
  );

  it("serves the fallback from the bundled assets, which browsers keep between visits", () => {
    expect(printerArtwork(null).imageUrl).toMatch(/^\/src\/assets\//);
  });

  it("keeps the fallback within 48 KiB at three times its largest size on screen", () => {
    const picture = readFileSync(join(process.cwd(), printerArtwork(null).imageUrl));

    expect(picture.byteLength).toBeLessThanOrEqual(48 * 1024);
    expect(picture.toString("latin1", 12, 16)).toBe("VP8X");
    expect(picture.readUIntLE(24, 3) + 1).toBe(LARGEST_CSS_PIXELS * 3);
    expect(picture.readUIntLE(27, 3) + 1).toBe(LARGEST_CSS_PIXELS * 3);
    expect(picture[20] & HAS_ALPHA).toBe(HAS_ALPHA);
  });
});
