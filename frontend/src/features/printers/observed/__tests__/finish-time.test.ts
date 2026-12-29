/** The end of a print is told as a clock time, and names the printer that frees up first. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { finishTime, nextFreePrinter } from "@/features/printers/observed/finish-time";
import type { FleetSummary } from "@/types";

type Row = FleetSummary["printers"][number];

const evening = new Date(2026, 0, 6, 22, 10);

function row(id: number, over: Partial<Row> = {}): Row {
  return {
    printer_id: id,
    name: `Printer ${id}`,
    status: "printing",
    progress: 0.5,
    remaining_minutes: 60,
    group: null,
    loaded_slots: [],
    nozzle_diameter_mm: null,
    current_job_id: id,
    current_job_name: "bracket",
    current_priority: null,
    next_job_id: null,
    next_job_name: null,
    next_priority: null,
    drain_mode: false,
    maintenance: false,
    pending_operator_release: false,
    failure_suspected: false,
    ...over,
  };
}

const free = (rows: Row[]) => nextFreePrinter(rows)?.printer_id ?? null;

describe("finishTime", () => {
  it("gives the clock time of a print that ends today", () => {
    expect(finishTime(95, evening)).toBe("23:45");
  });

  it("names the day of a print that ends tomorrow", () => {
    expect(finishTime(240, evening)).toBe("Wed 02:10");
  });

  it.each([null, undefined, 0, -5, Number.NaN])("says nothing for %s minutes", (minutes) => {
    expect(finishTime(minutes, evening)).toBeNull();
  });
});

describe("nextFreePrinter", () => {
  it("picks the print that ends first", () => {
    expect(free([row(1), row(2, { remaining_minutes: 12 }), row(3)])).toBe(2);
  });

  it("stays quiet while a printer is ready", () => {
    expect(free([row(1), row(2, { status: "ready", current_job_id: null })])).toBeNull();
  });

  it("skips a printer with another job waiting", () => {
    expect(free([row(1), row(2, { remaining_minutes: 5, next_job_id: 9 })])).toBe(1);
  });

  it.each([{ drain_mode: true }, { maintenance: true }, { pending_operator_release: true }])(
    "skips a printer held by %o",
    (hold) => {
      expect(free([row(1), row(2, { remaining_minutes: 5, ...hold })])).toBe(1);
    },
  );

  it("does not count a held printer as ready", () => {
    expect(free([row(1), row(2, { status: "ready", maintenance: true })])).toBe(1);
  });

  it("skips a print that names no end", () => {
    expect(free([row(1, { remaining_minutes: null })])).toBeNull();
  });
});
