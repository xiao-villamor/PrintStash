/*
 * Statistics, cost reports and the printer show the same readings and draw the
 * same kind of chart. Each owner below is the only place its rule may live, so
 * a new chart or a new energy figure cannot drift from the others.
 *
 * - Electricity: `src/lib/electricity.ts` owns units, digits and conversions.
 * - Charts: `src/lib/chart-style.ts` owns grid, ticks, cursors, stroke and the
 *   hovered dot; `src/components/ui/chart.tsx` owns the fill, colour key and
 *   hover card.
 */
// @vitest-environment node

import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.resolve(__dirname, "../../src");
const ELECTRICITY = "lib/electricity.ts";
const CHART_PARTS = "components/ui/chart.tsx";

function sourceFiles(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory())
      return entry.name === "__tests__" || entry.name === "locales" ? [] : sourceFiles(full);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [full] : [];
  });
}

const files = sourceFiles(root).map((file) => ({
  name: path.relative(root, file),
  text: fs.readFileSync(file, "utf8"),
}));

function offenders(pattern: RegExp, only: (name: string) => boolean = () => true) {
  return files.flatMap(({ name, text }) =>
    only(name)
      ? text
          .split("\n")
          .flatMap((line, index) => (pattern.test(line) ? [`${name}:${index + 1}`] : []))
      : [],
  );
}

const charts = files.filter(({ text }) => /from "recharts"/.test(text));

describe("electricity reads the same everywhere", () => {
  const elsewhere = (name: string) => name !== ELECTRICITY;

  it("writes electricity units only through the electricity formatter", () => {
    // A bare unit literal, or a unit glued onto an interpolated number. A lone
    // "W" is a key name; a watt unit is written with its leading space.
    expect(offenders(/(["'`])(\s?(k?Wh|mWh)| W)\1/, elsewhere)).toEqual([]);
    expect(offenders(/\}\s?(k?Wh|mWh)\b|\}\s?W`/, elsewhere)).toEqual([]);
  });

  it("converts plug readings only in the electricity formatter", () => {
    expect(
      offenders(
        /(mwh|energy|kwh|power|watts)[^\n]*\/\s*1_?000(_?000)?\b|\/\s*1_?000(_?000)?\b[^\n]*(mwh|energy|kwh|watts)/i,
        elsewhere,
      ),
    ).toEqual([]);
  });
});

describe("every chart uses the shared chart grammar", () => {
  it("draws charts only in modules that use the shared chart style", () => {
    expect(charts.length).toBeGreaterThan(0);
    expect(
      charts
        .filter(({ text }) => !text.includes('from "@/lib/chart-style"'))
        .map(({ name }) => name),
    ).toEqual([]);
  });

  it("styles chart chrome only through the shared chart style", () => {
    const inChart = (name: string) => charts.some((chart) => chart.name === name);
    expect(offenders(/<CartesianGrid(?! \{\.\.\.CHART_GRID\} \/>)/, inChart)).toEqual([]);
    expect(offenders(/\b(activeDot|cursor|tick)=\{\{/, inChart)).toEqual([]);
    expect(offenders(/\bfontSize=\{\d+\}/, inChart)).toEqual([]);
    expect(offenders(/strokeWidth=\{2\}/, inChart)).toEqual([]);
    // One margin leaves room for the last tick label on every chart.
    expect(offenders(/\bmargin=\{\{/, inChart)).toEqual([]);
  });

  it("colours print outcomes only through the shared outcome style", () => {
    const outcomeColour =
      /(completed|failed|cancelled)\b[^\n]*\b(bg-chart-\w+|var\(--chart-\d\)|var\(--destructive\))/i;
    expect(offenders(outcomeColour, (name) => name !== "lib/chart-style.ts")).toEqual([]);
  });

  it("draws chart decorations only with the shared chart parts", () => {
    expect(offenders(/<linearGradient\b/, (name) => name !== CHART_PARTS)).toEqual([]);
    const inChart = (name: string) => charts.some((chart) => chart.name === name);
    // A menu's popover surface is not a hover card.
    expect(offenders(/(?<!content)className="[^"]*\bbg-popover\b(?!-)/, inChart)).toEqual([]);
  });
});
