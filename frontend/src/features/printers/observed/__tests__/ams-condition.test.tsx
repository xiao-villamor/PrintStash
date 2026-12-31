/** Each AMS tells how dry it keeps its spools, by percentage or by the printer's grade. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AmsCondition } from "@/features/printers/observed";
import { renderApp } from "@/test-support/render";
import type { MaterialUnitCondition, PrinterSnapshot } from "@/types/printers";

function unit(over: Partial<MaterialUnitCondition> = {}): PrinterSnapshot {
  return {
    material_units: {
      units: [
        {
          unit: "0",
          name: "A",
          model: "ams",
          humidity_percent: null,
          dryness: null,
          temperature: null,
          drying_minutes: null,
          ...over,
        },
      ],
    },
  };
}

describe("AmsCondition", () => {
  it("shows the humidity percentage a unit measures", async () => {
    renderApp(
      <AmsCondition
        unit="0"
        snapshot={unit({ model: "ams_2_pro", humidity_percent: 18, dryness: 4, temperature: 26.4 })}
      />,
    );
    expect(await screen.findByText("AMS 2 Pro · Humidity 18% · 26 °C")).toBeVisible();
  });

  it("does not repeat the model a unit is named by", async () => {
    const lite = { unit: "16", name: "AMS lite 2", model: "ams_lite_a2", temperature: 26 } as const;
    renderApp(<AmsCondition unit="16" snapshot={unit(lite)} />);
    expect(await screen.findByText("26 °C")).toBeVisible();
  });

  it("shows the printer's grade when there is no percentage", async () => {
    renderApp(<AmsCondition unit="0" snapshot={unit({ dryness: 4 })} />);
    expect(await screen.findByText("Dryness 4 of 5")).toBeVisible();
  });

  it("shows how long the drying still takes", async () => {
    renderApp(<AmsCondition unit="0" snapshot={unit({ drying_minutes: 125 })} />);
    expect(await screen.findByText("Drying, 2h 5m left")).toBeVisible();
  });
});
