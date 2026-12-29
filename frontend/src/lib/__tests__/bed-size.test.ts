/** The bed of a printer is only offered when its model names one; a guess would place parts off the bed. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { getBedSize } from "@/lib/bed-size";

describe("getBedSize", () => {
  it.each([
    ["Bambu Lab A1 mini", 180, 180],
    ["Bambu Lab X1 Carbon", 256, 256],
    ["Original Prusa MINI+", 180, 180],
    ["Prusa MK4", 250, 210],
    ["Voron 2.4 350", 350, 350],
    ["Voron 2.4 300", 300, 300],
    ["Creality CR-10", 300, 300],
    ["Creality Ender 3", 220, 220],
  ])("knows the bed of %s", (model, x, y) => {
    expect(getBedSize(model)).toEqual({ x, y });
  });

  it.each(["Voron 2.4", "Home built", "", null, undefined])("does not guess for %j", (model) => {
    expect(getBedSize(model)).toBeNull();
  });
});
