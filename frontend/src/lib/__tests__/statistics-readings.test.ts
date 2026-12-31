/** Statistics readings keep small amounts legible instead of rounding them to zero. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { valueAxis } from "@/lib/chart-style";
import { gramsText, hoursText, weightScale, weightText } from "@/lib/statistics-readings";

describe("gramsText", () => {
  it.each([
    [0, "0 g"],
    [0.004, "0.004 g"],
    [0.72, "0.72 g"],
    [1.4316, "1.43 g"],
    [12.34, "12.3 g"],
    [847, "847 g"],
    [1400, "1,400 g"],
  ])("reads %s grams as %s", (grams, shown) => {
    expect(gramsText(grams)).toBe(shown);
  });
});

describe("weightText", () => {
  it.each([
    [0, "0 kg"],
    [0.00072, "0.72 g"],
    [0.0014316, "1.43 g"],
    [0.456, "456 g"],
    [0.99999, "1 kg"],
    [1, "1 kg"],
    [12.345, "12.35 kg"],
  ])("reads %s kg as %s", (kilograms, shown) => {
    expect(weightText(kilograms)).toBe(shown);
  });
});

describe("weightScale", () => {
  it("reads a chart of small prints in grams", () => {
    const amounts = [0.00072, null, 0.0014316];
    const axis = valueAxis(amounts, weightScale(amounts));

    expect(axis.ticks.map(axis.tickFormatter)).toEqual(["0", "0.5", "1", "1.5 g"]);
  });

  it("keeps kilograms on every tick once a reading reaches one", () => {
    const amounts = [0.4, 1.7];
    const axis = valueAxis(amounts, weightScale(amounts));

    expect(axis.ticks.map(axis.tickFormatter)).toEqual(["0", "0.5", "1", "1.5", "2 kg"]);
  });

  it("never reads a small weight as zero beside a large one", () => {
    expect(weightScale([0.00072, 5])(0.00072)).toBe("0.00072 kg");
  });
});

describe("hoursText on an axis", () => {
  it("names the unit of a tick that differs from the top one", () => {
    const axis = valueAxis([0.035], (hours) => hoursText(hours, 1));

    expect(axis.ticks.map(axis.tickFormatter)).toEqual(["0", "36s", "1m 12s", "1m 48s", "2m 24s"]);
  });
});
