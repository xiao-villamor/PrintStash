/** A figure reads alike everywhere: number, smaller unit, and a change chip that says if it is good news. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ChangeChip, Figure } from "@/components/statistics/figure";
import { changeVerdict, splitUnit } from "@/lib/statistics-readings";
import { renderApp } from "@/test-support/render";
import { reading } from "@/test-support/readings";

describe("splitUnit", () => {
  it.each([
    ["12.4 kg", { number: "12.4", space: " ", unit: "kg" }],
    ["87.5%", { number: "87.5", space: "", unit: "%" }],
    ["1 234,5 kWh", { number: "1 234,5", space: " ", unit: "kWh" }],
    ["173.01 JPY", { number: "173.01", space: " ", unit: "JPY" }],
    ["−3 °C", { number: "−3", space: " ", unit: "°C" }],
  ])("splits %s into its number and unit", (shown, parts) => {
    expect(splitUnit(shown)).toEqual(parts);
  });

  it.each(["$5.48", "2h 30m", "191", "Spool #4"])("keeps %s whole", (shown) => {
    expect(splitUnit(shown).unit).toBeNull();
  });
});

describe("changeVerdict", () => {
  const up = { amount: 12, unit: "percent", trend: "up" } as const;

  it("reads a rise by whether rising is good", () => {
    expect(changeVerdict(up, "up")).toBe("good");
    expect(changeVerdict(up, "down")).toBe("bad");
    expect(changeVerdict(up, "neither")).toBe("neutral");
    expect(changeVerdict({ ...up, trend: "flat" }, "up")).toBe("neutral");
  });
});

describe("Figure", () => {
  it("draws an unknown reading as a dash, never zero", () => {
    renderApp(<Figure label="Filament cost" shown={null} />);

    expect(screen.getByText("—")).toBeVisible();
    expect(screen.queryByText(/0\.00/)).toBeNull();
  });

  it("names the comparison for assistive technology", () => {
    renderApp(
      <Figure
        label="Completed prints"
        shown="191"
        change={{ amount: -5, unit: "percent", trend: "down" }}
        better="up"
      />,
    );

    expect(screen.getByText(reading("191"))).toBeVisible();
    expect(screen.getByText("−5%")).toHaveTextContent("−5% vs the period before");
  });

  it("tints a change by its verdict", () => {
    renderApp(<ChangeChip change={{ amount: 3, unit: "points", trend: "up" }} better="up" />);

    expect(screen.getByText("+3 pp")).toHaveClass("text-success");
  });

  it("keeps the change's screen-reader text inside the chip", () => {
    renderApp(<ChangeChip change={{ amount: 3, unit: "points", trend: "up" }} better="up" />);

    // The hidden text is absolutely placed; without a positioned chip around it
    // it lands at the page's own edge and lets the whole page scroll past its end.
    expect(screen.getByText("+3 pp")).toHaveClass("relative");
  });

  it("names the reading a change is measured from", () => {
    renderApp(
      <Figure
        shown="19"
        change={{ amount: -13.6, unit: "percent", trend: "down" }}
        better="down"
        before="22"
      />,
    );

    expect(screen.getByText("from 22")).toBeVisible();
  });
});
