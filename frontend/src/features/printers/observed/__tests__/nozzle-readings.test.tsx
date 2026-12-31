/** A printer with several nozzles shows each of them. One with a single nozzle does not change. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { NozzleReadings, PrintStageLine } from "@/features/printers/observed";
import { renderApp } from "@/test-support/render";
import type { PrinterSnapshot } from "@/types/printers";

const TWO: PrinterSnapshot = {
  "temperature_sensor nozzle T0": { side: "right", temperature: 38, target: 0 },
  "temperature_sensor nozzle T1": { side: "left", temperature: 218.4, target: 220 },
  toolhead: { extruder: "extruder1" },
};

async function readings(snapshot: PrinterSnapshot) {
  renderApp(<NozzleReadings snapshot={snapshot} />);
  const list = await screen.findByRole("list", { name: "Nozzles" });
  return within(list)
    .getAllByRole("listitem")
    .map((item) =>
      Array.from(item.querySelectorAll("p:first-child > span, p + p"), (part) => part.textContent),
    );
}

describe("NozzleReadings", () => {
  it("shows each nozzle from left to right", async () => {
    expect(await readings(TWO)).toEqual([
      ["Left nozzle", "Active", "218.4 °C", "Target 220 °C"],
      ["Right nozzle", "38 °C", "Target 0 °C"],
    ]);
  });

  it("names no active nozzle when the printer reports none", async () => {
    await readings({ ...TWO, toolhead: { extruder: null } });
    expect(screen.queryByText("Active")).toBeNull();
  });

  it("says that a reading is missing", async () => {
    const missing = { side: "right", temperature: null, target: null } as const;
    expect((await readings({ ...TWO, "temperature_sensor nozzle T0": missing }))[1]).toEqual([
      "Right nozzle",
      "Unavailable",
    ]);
  });

  it("numbers the nozzles of a printer that names no side", async () => {
    const names = await readings({
      "temperature_sensor nozzle T10": { temperature: 30 },
      "temperature_sensor nozzle T0": { temperature: 31 },
      "temperature_sensor nozzle T1": { temperature: 32 },
    });
    expect(names.map(([name]) => name)).toEqual(["Nozzle 1", "Nozzle 2", "Nozzle 11"]);
  });

  it("changes nothing for a printer with one nozzle", async () => {
    renderApp(
      <>
        <PrintStageLine snapshot={{ print_stats: { stage: "nozzle_cleaning" } }} />
        <NozzleReadings snapshot={{ "temperature_sensor nozzle T0": { temperature: 218 } }} />
      </>,
    );
    await screen.findByText("Cleaning the nozzle");
    expect(screen.queryByRole("list", { name: "Nozzles" })).toBeNull();
  });
});
