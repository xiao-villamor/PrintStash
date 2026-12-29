/** A stage, a pause reason or a fault is told in words, with its code to look up. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrinterFaults, PrintStageLine } from "@/features/printers/observed";
import { renderApp } from "@/test-support/render";
import type { PrinterFault, PrinterSnapshot } from "@/types/printers";

function fault(over: Partial<PrinterFault> = {}): PrinterSnapshot {
  return {
    faults: {
      active: [{ code: "0700_8011", severity: null, part: "ams", cause: null, ...over }],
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
