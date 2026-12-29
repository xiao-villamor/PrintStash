/** A stage, a pause reason or a fault is told in words, with its code to look up. */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrinterFaults, PrinterMaintenance, PrintStageLine } from "@/features/printers/observed";
import { renderApp } from "@/test-support/render";
import type { MaintenanceTask, PrinterFault, PrinterSnapshot } from "@/types/printers";

const BAMBU = { provider: "bambu_lan" } as const;
const CARBON_2 = {
  provider: "elegoo_centauri",
  provider_variant: "elegoo_centauri_carbon_2",
} as const;
const CARBON = { ...CARBON_2, provider_variant: "elegoo_centauri_carbon" } as const;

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

  it.each([
    ["en", "Paused: no filament flows"],
    ["es", "En pausa: no pasa filamento"],
    ["de", "Angehalten: Es fließt kein Filament"],
    ["fr", "En pause : le filament n’avance pas"],
    ["ja", "一時停止：フィラメントが流れていません"],
    ["zh-CN", "已暂停：耗材没有流动"],
  ] as const)("says in %s that no filament flows", async (locale, words) => {
    renderApp(<PrintStageLine snapshot={{ print_stats: { stage: "paused_no_flow" } }} />, {
      locale,
    });
    expect(await screen.findByText(words)).toBeVisible();
  });

  it.each([
    ["en", "Paused from an app"],
    ["es", "En pausa desde una aplicación"],
    ["de", "Von einer App angehalten"],
    ["fr", "Mise en pause depuis une application"],
    ["ja", "アプリから一時停止しました"],
    ["zh-CN", "已由应用暂停"],
  ] as const)("does not deny in %s that PrintStash paused it", async (locale, words) => {
    renderApp(<PrintStageLine snapshot={{ print_stats: { stage: "paused_by_app" } }} />, {
      locale,
    });
    expect(await screen.findByText(words)).toBeVisible();
  });
});

describe("PrinterFaults", () => {
  it("explains a known cause", async () => {
    renderApp(<PrinterFaults printer={BAMBU} snapshot={fault({ cause: "filament_runout" })} />);
    expect(await screen.findByText("The filament ran out. Load another spool.")).toBeVisible();
  });

  it("names the part when the cause is unknown", async () => {
    renderApp(<PrinterFaults printer={BAMBU} snapshot={fault()} />);
    expect(await screen.findByText("The AMS reports a problem.")).toBeVisible();
  });

  it("names the printer when even the part is unknown", async () => {
    renderApp(<PrinterFaults printer={BAMBU} snapshot={fault({ part: null })} />);
    expect(await screen.findByText("The printer reports a problem.")).toBeVisible();
  });

  it("links a health code to its own page", async () => {
    const code = "0300_0100_0001_0007";
    renderApp(<PrinterFaults printer={BAMBU} snapshot={fault({ code, severity: "serious" })} />);
    expect(await screen.findByRole("link", { name: /0300_0100_0001_0007/ })).toHaveAttribute(
      "href",
      `https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/${code}`,
    );
    expect(screen.getByText("Serious")).toBeVisible();
  });

  it("links a print error to the page where codes are searched", async () => {
    renderApp(<PrinterFaults printer={BAMBU} snapshot={fault()} />);
    expect(await screen.findByRole("link", { name: /0700_8011/ })).toHaveAttribute(
      "href",
      "https://wiki.bambulab.com/en/hms/home",
    );
  });
});

describe("Faults of an Elegoo printer", () => {
  it("explains a known code and links it to Elegoo's list", async () => {
    const snapshot = fault({ code: "1251", part: null, cause: "filament_station_jam" });
    renderApp(<PrinterFaults printer={CARBON_2} snapshot={snapshot} />);
    expect(await screen.findByText("The filament is stuck in the material station.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Look up 1251 on Elegoo's website" })).toHaveAttribute(
      "href",
      "https://wiki.elegoo.com/en/centauri-carbon-2-combo#error-code",
    );
  });

  it("shows the code of a fault nobody explains", async () => {
    renderApp(<PrinterFaults printer={CARBON_2} snapshot={fault({ code: "1299", part: null })} />);
    expect(await screen.findByText("The printer reports a problem.")).toBeVisible();
    expect(screen.getByText("1299")).toBeVisible();
  });

  it("shows a code without a link when no page lists it", async () => {
    const snapshot = fault({ code: "1", part: null, cause: "file_damaged" });
    renderApp(<PrinterFaults printer={CARBON} snapshot={snapshot} />);
    expect(await screen.findByText("The print file is damaged. Send it again.")).toBeVisible();
    expect(screen.getByText("1")).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
  });
});

describe("PrinterMaintenance", () => {
  it("lists every request for upkeep under its own title", async () => {
    renderApp(<PrinterMaintenance printer={BAMBU} snapshot={upkeep(TASKS)} />);
    const section = await screen.findByRole("region", { name: "Maintenance" });
    expect(within(section).getAllByRole("listitem")).toHaveLength(TASKS.length);
    expect(within(section).getByText("Lubricate the lead screws.")).toBeVisible();
  });

  it("links the code to the page where codes are searched", async () => {
    renderApp(<PrinterMaintenance printer={BAMBU} snapshot={upkeep(["clean_laser"])} />);
    expect(await screen.findByRole("link", { name: /0501_0400_0003_0000/ })).toHaveAttribute(
      "href",
      "https://wiki.bambulab.com/en/hms/home",
    );
  });

  it("speaks the reader's language", async () => {
    renderApp(<PrinterMaintenance printer={BAMBU} snapshot={upkeep(["clean_air_filter"])} />, {
      locale: "es",
    });
    expect(await screen.findByRole("region", { name: "Mantenimiento" })).toHaveTextContent(
      "Limpia o cambia el filtro de aire.",
    );
  });

  it("leaves a fault to the list of faults", async () => {
    renderApp(
      <>
        <PrintStageLine snapshot={{ print_stats: { stage: "nozzle_cleaning" } }} />
        <PrinterMaintenance printer={BAMBU} snapshot={fault()} />
      </>,
    );
    await screen.findByText("Cleaning the nozzle");
    expect(screen.queryByRole("region", { name: "Maintenance" })).toBeNull();
  });

  it("does not show upkeep as a fault", async () => {
    renderApp(
      <>
        <PrinterFaults printer={BAMBU} snapshot={upkeep(["clean_laser"])} />
        <PrinterMaintenance printer={BAMBU} snapshot={upkeep(["clean_laser"])} />
      </>,
    );
    await screen.findByRole("region", { name: "Maintenance" });
    expect(screen.queryByRole("list", { name: "Reported by the printer" })).toBeNull();
  });
});
