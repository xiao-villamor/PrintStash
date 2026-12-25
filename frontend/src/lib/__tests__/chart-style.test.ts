/** The shared chart grammar sizes value axes for their labels and colours outcomes alike. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { bucketHoldsNow } from "@/components/statistics/chart-format";
import { niceTicks, OUTCOME_STYLE, valueAxis, valueAxisWidth } from "@/lib/chart-style";

describe("valueAxisWidth", () => {
  it("widens for longer labels so a currency or unit never clips", () => {
    const narrow = valueAxisWidth([3, 9], String);
    const wide = valueAxisWidth([1200, 4800], (value) => `€${value.toFixed(2)}`);

    expect(wide).toBeGreaterThan(narrow);
    expect(valueAxisWidth([2.5], (value) => `${value.toFixed(2)} kg`)).toBeGreaterThanOrEqual(
      Math.ceil("3.13 kg".length * 6.6),
    );
  });

  it("stays within its bounds, ignoring gaps", () => {
    expect(valueAxisWidth([], String)).toBe(32);
    expect(valueAxisWidth([null, undefined], String)).toBe(32);
    expect(valueAxisWidth([1], () => "1,234,567,890.12 USD")).toBe(96);
  });
});

describe("niceTicks", () => {
  it("steps from zero past the top in round numbers", () => {
    expect(niceTicks(2.09)).toEqual([0, 1, 2, 3]);
    expect(niceTicks(0.6)).toEqual([0, 0.2, 0.4, 0.6]);
    expect(niceTicks(98)).toEqual([0, 25, 50, 75, 100]);
  });

  it("never steps a count by a fraction", () => {
    expect(niceTicks(1, { integers: true })).toEqual([0, 1]);
    expect(niceTicks(12, { integers: true })).toEqual([0, 5, 10, 15]);
  });

  it("draws an empty scale when nothing was measured", () => {
    expect(niceTicks(0)).toEqual([0, 1]);
  });
});

describe("valueAxis", () => {
  const kg = (value: number) => `${value} kg`;

  it("writes a trailing unit once, on the top tick", () => {
    const axis = valueAxis([2.09, 1.7, null], kg);

    expect(axis.ticks).toEqual([0, 1, 2, 3]);
    expect(axis.domain).toEqual([0, 3]);
    expect(axis.ticks.map(axis.tickFormatter)).toEqual(["0", "1", "2", "3 kg"]);
  });

  it("keeps a leading unit on every tick", () => {
    const axis = valueAxis([9], (value) => `$${value}`);

    expect(axis.ticks.map(axis.tickFormatter)).toEqual(["$0", "$2.5", "$5", "$7.5", "$10"]);
  });

  it("holds a rate to its fixed domain", () => {
    const axis = valueAxis([0.4], (value) => `${value * 100}%`, { domain: [0, 1] });

    expect(axis.domain).toEqual([0, 1]);
    expect(axis.ticks.at(-1)).toBe(1);
  });
});

describe("bucketHoldsNow", () => {
  const now = new Date(2026, 11, 15, 12);

  it("knows the bucket holding today is still running, at every step", () => {
    expect(bucketHoldsNow("2026-12-15", "day", now)).toBe(true);
    expect(bucketHoldsNow("2026-12-14", "day", now)).toBe(false);
    expect(bucketHoldsNow("2026-12-13", "week", now)).toBe(true);
    expect(bucketHoldsNow("2026-12-01", "month", now)).toBe(true);
    expect(bucketHoldsNow("2026-11-01", "month", now)).toBe(false);
  });

  it("treats a malformed bucket as settled", () => {
    expect(bucketHoldsNow("not-a-day", "day", now)).toBe(false);
  });
});

describe("OUTCOME_STYLE", () => {
  it("gives each outcome its own colour", () => {
    const fills = Object.values(OUTCOME_STYLE).map((style) => style.fill);
    expect(new Set(fills).size).toBe(fills.length);
  });
});
