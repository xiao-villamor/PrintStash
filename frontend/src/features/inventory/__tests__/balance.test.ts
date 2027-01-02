/**
 * The arithmetic between what a scale shows and what a spool holds. The server keeps whole
 * milligrams, so a rounding slip here would preview one balance and save another.
 */
import { describe, expect, it } from "vitest";

import { balanceAfter, gramsText, readWeight, weightChange } from "@/features/inventory/balance";

describe("readWeight", () => {
  it.each([
    { label: "whole grams", input: "825", grams: 825 },
    { label: "a decimal point", input: "825.5", grams: 825.5 },
    { label: "a decimal comma", input: "825,5", grams: 825.5 },
    { label: "the finest step", input: "0.001", grams: 0.001 },
    { label: "zero", input: "0", grams: 0 },
    { label: "a minus sign", input: "-20", grams: -20 },
    { label: "a typographic minus", input: "−20", grams: -20 },
    { label: "a plus sign", input: " +20 ", grams: 20 },
  ])("reads $label", ({ input, grams }) => {
    expect(readWeight(input)).toEqual({ grams });
  });

  it.each(["", "  ", "-", "abc", "1 kg", "--5"])("refuses %j as a weight", (input) => {
    expect(readWeight(input)).toEqual({ problem: "number" });
  });

  it("refuses more detail than a milligram", () => {
    expect(readWeight("1.0005")).toEqual({ problem: "precision" });
  });
});

describe("balanceAfter", () => {
  const spool = { remaining_g: 0.3, tare_g: 200 };

  it.each([
    { kind: "gross", grams: 825, expected: 625 },
    { kind: "net", grams: 625, expected: 625 },
    { kind: "adjust", grams: -0.1, expected: 0.2 },
  ] as const)("applies a $kind reading", ({ kind, grams, expected }) => {
    expect(balanceAfter(spool, kind, grams)).toBe(expected);
  });

  it("never guesses the weight of the empty spool", () => {
    expect(() => balanceAfter({ remaining_g: 100, tare_g: null }, "gross", 825)).toThrow(
      "spool_tare_unknown",
    );
  });
});

describe("weightChange", () => {
  it("keeps milligrams exact", () => {
    expect(weightChange(0.3, 0.1)).toBe(-0.2);
  });
});

describe("gramsText", () => {
  it("signs a change", () => {
    expect(gramsText(20, { signed: true })).toBe("+20 g");
  });
});
