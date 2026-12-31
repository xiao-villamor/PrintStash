/** The picker and Materials resolve the same recorded catalog facts. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  buildSpoolSearchIndex,
  isLowSpool,
  spoolDisplayColor,
  spoolFillPercent,
  spoolMatcher,
  spoolWeight,
} from "@/features/printers/spool-display";
import { aSpool } from "@/test-support/factories";

const rows = [
  aSpool({ id: 2, name: "Printer coupon", location: "B · 04" }),
  aSpool({ id: 3 }),
  aSpool({
    id: 5,
    filament_name: "Deep Blue",
    location: "Cajón 3",
    material: "PETG",
    vendor_name: "Estuario",
    color_hex: "0000FF",
  }),
  aSpool({ id: 9, filament_name: null, location: "Cajón 3", color_hex: "#000000" }),
  aSpool({ id: 23, color_hex: "234567" }),
  aSpool({ id: 112, color_hex: "#123456", location: "Shelf 112" }),
  aSpool({ id: 123456 }),
];

describe("spoolMatcher", () => {
  it.each([
    ["#2", [2]],
    ["2", [2]],
    ["#12", []],
    ["#3", [3]],
    ["3", [3, 5, 9]],
    ["Cajon 3", [5, 9]],
    ["#5 Cajon 3", [5]],
    ["B · 04", [2]],
    ["PETG", [5]],
    ["estuario petg", [5]],
    ["Deep Blue", [5]],
    ["Printer coupon", [2]],
    ["black", [9]],
    ["#000000", [9]],
    ["0000ff", [5]],
    ["234567", [23]],
    ["#123456", [123456]],
    ["123456", [112, 123456]],
    ["04", [2]],
    ["black PETG", []],
    ["  ", [2, 3, 5, 9, 23, 112, 123456]],
  ] as const)("matches only recorded spools for %j", (input, ids) => {
    const matches = spoolMatcher(buildSpoolSearchIndex(rows), input);
    expect(rows.filter((spool) => matches(spool.id)).map((spool) => spool.id)).toEqual(ids);
  });

  it("searches the end of a label beyond the write snapshot limit", () => {
    const row = aSpool({ filament_name: `${"🧵".repeat(256)} original label suffix` });
    expect(spoolMatcher(buildSpoolSearchIndex([row]), "original label suffix")(row.id)).toBe(true);
  });

  it.each([
    ["PLA 850", [12]],
    ["850", [12, 850]],
    ["#850", [850]],
    ["85", []],
    ["Maker 404", [12]],
    ["21 threads", [12]],
  ] as const)("resolves the full numeric token in %j", (query, expected) => {
    const catalog = [
      aSpool({
        id: 12,
        name: "21 threads",
        vendor_name: "Maker 404",
        filament_name: "PLA 850",
        location: "Workshop",
      }),
      aSpool({ id: 850, name: "Nylon", filament_name: "PA", material: "PA" }),
    ];
    const matches = spoolMatcher(buildSpoolSearchIndex(catalog), query);
    expect(catalog.map((spool) => spool.id).filter(matches)).toEqual(expected);
  });
});

describe("spoolDisplayColor", () => {
  it.each([
    ["ff0000", { hex: "#FF0000", label: "Red" }],
    ["#00aacc", { hex: "#00AACC", label: "Cyan" }],
    [null, null],
    ["var(--accent)", null],
  ] as const)("names the color for %j and keeps its exact code", (raw, expected) => {
    expect(spoolDisplayColor(raw)).toEqual(expected);
  });
});

describe("everyday color names", () => {
  it.each([
    ["#F4F4F0", "White"],
    ["#FFFFF0", "White"],
    ["#1A1A1A", "Black"],
    ["#282828", "Black"],
    ["#8A8D8F", "Gray"],
    ["#C1272D", "Red"],
    ["#F5B7B1", "Pink"],
    ["#F08080", "Pink"],
    ["#FF69B4", "Pink"],
    ["#F72323", "Red"],
    ["#FF6A13", "Orange"],
    ["#5C4033", "Brown"],
    ["#3B2F0B", "Brown"],
    ["#E8D8C0", "Beige"],
    ["#F4EE2A", "Yellow"],
    ["#2E8B57", "Green"],
    ["#0ACC38", "Green"],
    ["#1F6FEB", "Blue"],
    ["#0A2989", "Blue"],
    ["#5E43B7", "Purple"],
    ["#6A0572", "Purple"],
    ["#D02090", "Magenta"],
  ])("calls %s %s", (hex, label) => {
    expect(spoolDisplayColor(hex)?.label).toBe(label);
  });
});

describe("spoolWeight", () => {
  it.each([
    [null, "Unknown"],
    [0, "Exhausted"],
    [0.15, "0.15 g"],
    [0.001, "0.001 g"],
    [0.0001, "< 0.001 g"],
    [-0.0001, "Exhausted (-0.0001 g)"],
  ] as const)("shows the reported balance for %j g", (grams, expected) => {
    expect(spoolWeight(grams)).toBe(expected);
  });
});

describe("spoolFillPercent", () => {
  it.each([
    [812, 188, 81.2],
    [1000, 0, 100],
    [0, 1000, 0],
    [-4, 1004, 0],
    [500, -20, 100],
    [500, null, null],
    [null, 200, null],
  ])("reads %s g left after %s g used as %s%%", (remaining_weight, used_weight, expected) => {
    expect(spoolFillPercent({ remaining_weight, used_weight })).toBe(expected);
  });

  it("marks a spool low at or below fifteen percent", () => {
    expect(isLowSpool(15)).toBe(true);
    expect(isLowSpool(15.1)).toBe(false);
  });
});
