/** A panel header's choices always land on a panel shape the server accepts. */
import { describe, expect, it } from "vitest";

import type { BusinessMetricRow } from "@/lib/api/analytics";
import type { DashboardPanel, TrendPanel } from "@/lib/api/dashboards";
import {
  formatMeasure,
  groupingsFor,
  measureValue,
  movePanel,
  newPanelId,
  panelTitle,
  placePanels,
  printerValues,
  removePanel,
  withGrouping,
  withPrinter,
  withSubject,
} from "@/lib/dashboard-panels";

const trend: TrendPanel = {
  id: "a",
  kind: "trend",
  measure: "completed_prints",
  step: "week",
  chart: "bars",
  printer_id: 4,
  width: 2,
};

function row(bucket: string, values: BusinessMetricRow["values"], printer?: [number, string]) {
  return {
    keys: { bucket, ...(printer && { printer_id: printer[0], printer_name: printer[1] }) },
    n: 1,
    values,
  };
}

describe("withSubject", () => {
  it("keeps the rest of the panel when the measure changes", () => {
    expect(withSubject(trend, "print_cost")).toEqual({ ...trend, measure: "print_cost" });
  });

  it("keeps the printer when switching to failure causes", () => {
    expect(withSubject(trend, "failure_causes")).toEqual({
      id: "a",
      width: 2,
      kind: "failure_causes",
      printer_id: 4,
    });
  });

  it("turns print hours per printer into a daily trend", () => {
    const perPrinter: DashboardPanel = {
      id: "b",
      kind: "by_printer",
      measure: "success_rate",
      width: 1,
    };

    expect(withSubject(perPrinter, "print_hours")).toMatchObject({
      kind: "trend",
      measure: "print_hours",
      step: "day",
      printer_id: null,
    });
  });

  it("starts a measure picked over materials as a daily line on the same printer", () => {
    const materials: DashboardPanel = { id: "c", kind: "materials", printer_id: 2, width: 1 };

    expect(withSubject(materials, "success_rate")).toEqual({
      id: "c",
      width: 1,
      kind: "trend",
      measure: "success_rate",
      step: "day",
      chart: "line",
      printer_id: 2,
    });
  });
});

describe("withGrouping", () => {
  it.each([
    ["total", { kind: "figure", measure: "completed_prints", printer_id: 4 }],
    ["printer", { kind: "by_printer", measure: "completed_prints" }],
    ["month", { kind: "trend", step: "month", chart: "bars", printer_id: 4 }],
  ] as const)("groups %s into its own kind of panel", (grouping, stored) => {
    const next = withGrouping(trend, grouping);

    expect(next).toMatchObject({ id: "a", width: 2, ...stored });
  });

  it("drops the printer once the panel compares printers", () => {
    expect(withGrouping(trend, "printer")).not.toHaveProperty("printer_id");
  });

  it("leaves failure causes as they are", () => {
    const causes: DashboardPanel = { id: "d", kind: "failure_causes", printer_id: null, width: 1 };

    expect(withGrouping(causes, "week")).toBe(causes);
  });
});

describe("groupingsFor", () => {
  it("offers no per-printer split of print hours", () => {
    expect(groupingsFor("print_hours")).not.toContain("printer");
  });

  it("offers no grouping for materials", () => {
    expect(groupingsFor("materials")).toEqual([]);
  });
});

describe("withPrinter", () => {
  it("narrows a panel to one printer", () => {
    expect(withPrinter(trend, 9)).toEqual({ ...trend, printer_id: 9 });
  });

  it("ignores a printer for a panel that compares printers", () => {
    const perPrinter: DashboardPanel = {
      id: "b",
      kind: "by_printer",
      measure: "print_cost",
      width: 1,
    };

    expect(withPrinter(perPrinter, 9)).toBe(perPrinter);
  });
});

describe("panel lists", () => {
  const panels: DashboardPanel[] = ["a", "b", "c"].map((id) => ({ ...trend, id }));

  it.each([
    ["c", 0, ["c", "a", "b"]],
    ["a", 1, ["b", "a", "c"]],
    ["a", 9, ["b", "c", "a"]],
    ["b", -3, ["b", "a", "c"]],
  ] as const)("moves %s to position %i", (id, index, order) => {
    expect(movePanel(panels, id, index).map((panel) => panel.id)).toEqual(order);
  });

  it("removes one panel", () => {
    expect(removePanel(panels, "b").map((panel) => panel.id)).toEqual(["a", "c"]);
  });

  it("gives new panels ids the dashboard does not use", () => {
    const rolls = [0, 0, 0.5];
    const placed = placePanels(
      [
        { kind: "materials", printer_id: null, width: 1 },
        { kind: "materials", printer_id: null, width: 1 },
      ],
      [{ ...trend, id: newPanelId([], () => 0) }],
      () => rolls.shift() ?? 0.9,
    );

    expect(new Set([trend.id, ...placed.map((panel) => panel.id)]).size).toBe(3);
  });
});

describe("measureValue", () => {
  it("sums a measurement across buckets", () => {
    const rows = [
      row("2026-03-01", { completed: { value: 3, n: 3 } }),
      row("2026-03-02", { completed: { value: 4, n: 4 } }),
    ];

    expect(measureValue(rows, "completed_prints")).toBe(7);
  });

  it("pools a rate over its prints rather than averaging days", () => {
    const rows = [
      row("2026-03-01", { success_rate: { numerator: 1, denominator: 1, n: 1 } }),
      row("2026-03-02", { success_rate: { numerator: 6, denominator: 9, n: 9 } }),
    ];

    expect(measureValue(rows, "success_rate")).toBe(0.7);
  });

  it("has no rate for a period without prints", () => {
    expect(measureValue([], "success_rate")).toBeNull();
  });

  it("counts a period without prints as zero", () => {
    expect(measureValue([], "print_hours")).toBe(0);
  });
});

describe("printerValues", () => {
  const rows = [
    row("2026-03", { completed: { value: 8, n: 8 }, failed: { value: 1, n: 1 } }, [1, "Voron"]),
    row("2026-02", { completed: { value: 1, n: 1 }, failed: { value: 0, n: 0 } }, [1, "Voron"]),
    row("2026-03", { completed: { value: 3, n: 3 }, failed: { value: 3, n: 3 } }, [2, "Ender"]),
  ];

  it("totals each printer's buckets, largest first", () => {
    expect(printerValues(rows, "completed_prints")).toEqual([
      { id: 1, name: "Voron", value: 9 },
      { id: 2, name: "Ender", value: 3 },
    ]);
  });

  it("rates each printer over its own decided prints", () => {
    expect(printerValues(rows, "success_rate").map((printer) => printer.value)).toEqual([0.9, 0.5]);
  });

  it("reads filament per printer in kilograms", () => {
    const grams = [row("2026-03", { filament_g: { value: 1500, n: 2 } }, [1, "Voron"])];

    expect(printerValues(grams, "filament_kg")[0]?.value).toBe(1.5);
  });
});

describe("panelTitle", () => {
  it("names the measure with its grouping", () => {
    expect(panelTitle(trend)).toBe("Completed prints by week");
  });

  it("names failure causes alone", () => {
    expect(panelTitle({ id: "x", kind: "failure_causes", printer_id: null, width: 1 })).toBe(
      "Failure causes",
    );
  });
});

describe("formatMeasure", () => {
  it.each([
    ["success_rate", 0.912, "91.2%"],
    ["print_hours", 12.34, "12.3 h"],
    ["filament_kg", 0.456, "0.46 kg"],
    ["completed_prints", 42, "42"],
  ] as const)("shows %s as %s", (measure, value, shown) => {
    expect(formatMeasure(measure, value, null)).toBe(shown);
  });

  it("shows cost in the vault's currency", () => {
    expect(formatMeasure("print_cost", 12.5, "EUR")).toMatch(/12\.50/);
  });
});
