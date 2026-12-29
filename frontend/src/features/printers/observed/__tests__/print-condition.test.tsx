/** A stage, a pause reason or a fault is told in words, with its code to look up. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrinterFaults, PrinterMaintenance, PrintStageLine } from "@/features/printers/observed";
import { renderApp } from "@/test-support/render";
import type { MaintenanceTask, PrinterFault, PrinterSnapshot } from "@/types/printers";

function fault(over: Partial<PrinterFault> = {}): PrinterSnapshot {
  return {
    faults: {
      active: [{ code: "0700_8011", severity: null, part: "ams", cause: null, ...over }],
      maintenance: [],
    },
  };
}

const TASKS = [
  "clean_carbon_rods",
  "lubricate_lead_screws",
  "lubricate_linear_rods",
  "lubricate_rails",
  "clean_hotend_changer",
  "replace_hotend_latch",
  "clean_air_filter",
  "clean_laser",
  "replace_air_filter",
] satisfies MaintenanceTask[];

function upkeep(tasks: readonly MaintenanceTask[]): PrinterSnapshot {
  return {
    faults: {
      active: [],
      maintenance: tasks.map((task, index) => ({ code: `0501_0400_0003_000${index}`, task })),
    },
  };
}

describe("PrintStageLine", () => {
  it("says what the printer does inside the print", async () => {
    renderApp(<PrintStageLine snapshot={{ print_stats: { stage: "nozzle_cleaning" } }} />);
    expect(await screen.findByText("Cleaning the nozzle")).toBeVisible();
  });

  it("says why a print is paused in the reader's language", async () => {
    renderApp(<PrintStageLine snapshot={{ print_stats: { stage: "paused_filament_runout" } }} />, {
      locale: "es",
    });
    expect(await screen.findByText("En pausa: se acabó el filamento")).toBeVisible();
  });
});

describe("PrinterFaults", () => {
  it("explains a known cause", async () => {
    renderApp(<PrinterFaults snapshot={fault({ cause: "filament_runout" })} />);
    expect(await screen.findByText("The filament ran out. Load another spool.")).toBeVisible();
  });

  it("names the part when the cause is unknown", async () => {
    renderApp(<PrinterFaults snapshot={fault()} />);
    expect(await screen.findByText("The AMS reports a problem.")).toBeVisible();
  });

  it("names the printer when even the part is unknown", async () => {
    renderApp(<PrinterFaults snapshot={fault({ part: null })} />);
    expect(await screen.findByText("The printer reports a problem.")).toBeVisible();
  });

  it("links a health code to its own page", async () => {
    const code = "0300_0100_0001_0007";
    renderApp(<PrinterFaults snapshot={fault({ code, severity: "serious" })} />);
    expect(await screen.findByRole("link", { name: /0300_0100_0001_0007/ })).toHaveAttribute(
      "href",
      `https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/${code}`,
    );
    expect(screen.getByText("Serious")).toBeVisible();
  });

  it("links a print error to the page where codes are searched", async () => {
    renderApp(<PrinterFaults snapshot={fault()} />);
    expect(await screen.findByRole("link", { name: /0700_8011/ })).toHaveAttribute(
      "href",
      "https://wiki.bambulab.com/en/hms/home",
    );
  });
});

describe("PrinterMaintenance", () => {
  it("lists every request for upkeep under its own title", async () => {
    renderApp(<PrinterMaintenance snapshot={upkeep(TASKS)} />);
    const section = await screen.findByRole("region", { name: "Maintenance" });
    expect(within(section).getAllByRole("listitem")).toHaveLength(TASKS.length);
    expect(within(section).getByText("Lubricate the lead screws.")).toBeVisible();
  });

  it("links the code to the page where codes are searched", async () => {
    renderApp(<PrinterMaintenance snapshot={upkeep(["clean_laser"])} />);
    expect(await screen.findByRole("link", { name: /0501_0400_0003_0000/ })).toHaveAttribute(
      "href",
      "https://wiki.bambulab.com/en/hms/home",
    );
  });

  it("speaks the reader's language", async () => {
    renderApp(<PrinterMaintenance snapshot={upkeep(["clean_air_filter"])} />, { locale: "es" });
    expect(await screen.findByRole("region", { name: "Mantenimiento" })).toHaveTextContent(
      "Limpia o cambia el filtro de aire.",
    );
  });

  it("leaves a fault to the list of faults", async () => {
    renderApp(
      <>
        <PrintStageLine snapshot={{ print_stats: { stage: "nozzle_cleaning" } }} />
        <PrinterMaintenance snapshot={fault()} />
      </>,
    );
    await screen.findByText("Cleaning the nozzle");
    expect(screen.queryByRole("region", { name: "Maintenance" })).toBeNull();
  });

  it("does not show upkeep as a fault", async () => {
    renderApp(
      <>
        <PrinterFaults snapshot={upkeep(["clean_laser"])} />
        <PrinterMaintenance snapshot={upkeep(["clean_laser"])} />
      </>,
    );
    await screen.findByRole("region", { name: "Maintenance" });
    expect(screen.queryByRole("list", { name: "Reported by the printer" })).toBeNull();
  });
});
