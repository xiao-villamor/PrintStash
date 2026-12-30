/*
 * A thick bar on one side of a card, row or icon is decoration: the background
 * already marks the selection and a dot marks a state. Nothing else fails when
 * one comes back, so this reads the sources. A quotation keeps its rule.
 */
import { describe, expect, it } from "vitest";

const SOURCES = import.meta.glob<string>(
  ["/src/**/*.{ts,tsx,css}", "/packages/*/src/**/*.{ts,tsx,css}", "!**/__tests__/**"],
  { query: "?raw", import: "default", eager: true },
);
const STRIPE =
  /\bborder-[lrse]-(?:[2-9]|\[)|border-(?:left|right|inline-start|inline-end): ?[2-9]px|(?:before|after):w-\[[2-9]px\]/;

function stripedLines(sources: Record<string, string>): string[] {
  return Object.entries(sources).flatMap(([path, source]) =>
    source
      .split("\n")
      .filter((line) => STRIPE.test(line) && !line.includes("blockquote"))
      .map((line) => `${path}: ${line.trim()}`),
  );
}

describe("side stripes", () => {
  it.each([
    'className="border-s-2 border-foreground"',
    'className="border-l-[3px]"',
    "border-inline-start: 3px solid var(--warning);",
    'className="before:w-[3px] before:bg-primary"',
  ])("recognizes %s", (line) => {
    expect(stripedLines({ "a.tsx": line })).toEqual([`a.tsx: ${line}`]);
  });

  it("allows a hairline divider", () => {
    expect(stripedLines({ "a.tsx": 'className="border-l border-border"' })).toEqual([]);
  });

  it("finds none in the application", () => {
    expect(Object.keys(SOURCES).length).toBeGreaterThan(500);
    expect(stripedLines(SOURCES)).toEqual([]);
  });
});
