/** A panel header's choices always land on a panel shape the server accepts. */
// @vitest-environment node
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
  orderOf,
  PANEL_TEMPLATES,
  scopesOf,
  withCollection,
  withGrouping,
  withMaterial,
  withOrder,
  withPrinter,
  withSubject,
} from "@/lib/dashboard-panels";

const trend: TrendPanel = {
  id: "a",
  kind: "trend",
  collection_id: null,
  material_type: null,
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
      sort_by: "value",
      direction: "desc",
      collection_id: null,
      material_type: null,
      printer_id: 4,
    });
  });

  it("turns print hours per printer into a daily trend", () => {
    const perPrinter: DashboardPanel = {
      id: "b",
      kind: "by_printer",
      sort_by: "value",
      direction: "desc",
      collection_id: null,
      material_type: null,
      measure: "success_rate",
      width: 1,
    };

    expect(withSubject(perPrinter, "print_hours")).toMatchObject({
      kind: "trend",
      collection_id: null,
      material_type: null,
      measure: "print_hours",
      step: "day",
      printer_id: null,
    });
  });

  it("starts a measure picked over materials as a daily line on the same printer", () => {
    const materials: DashboardPanel = {
      id: "c",
      kind: "materials",
      sort_by: "value",
      direction: "desc",
      collection_id: null,
      material_type: null,
      printer_id: 2,
      width: 1,
    };

    expect(withSubject(materials, "success_rate")).toEqual({
      id: "c",
      width: 1,
      kind: "trend",
      collection_id: null,
      material_type: null,
      measure: "success_rate",
      step: "day",
      chart: "line",
      printer_id: 2,
    });
  });
});

describe("withGrouping", () => {
  it.each([
    [
      "total",
      {
        kind: "figure",
        collection_id: null,
        material_type: null,
        measure: "completed_prints",
        printer_id: 4,
      },
    ],
    [
      "printer",
      {
        kind: "by_printer",
        sort_by: "value",
        direction: "desc",
        collection_id: null,
        material_type: null,
        measure: "completed_prints",
      },
    ],
    [
      "month",
      {
        kind: "trend",
        collection_id: null,
        material_type: null,
        step: "month",
        chart: "bars",
        printer_id: 4,
      },
    ],
  ] as const)("groups %s into its own kind of panel", (grouping, stored) => {
    const next = withGrouping(trend, grouping);

    expect(next).toMatchObject({ id: "a", width: 2, ...stored });
  });

  it("drops the printer once the panel compares printers", () => {
    expect(withGrouping(trend, "printer")).not.toHaveProperty("printer_id");
  });

  it("leaves failure causes as they are", () => {
    const causes: DashboardPanel = {
      id: "d",
      kind: "failure_causes",
      sort_by: "value",
      direction: "desc",
      collection_id: null,
      material_type: null,
      printer_id: null,
      width: 1,
    };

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
      sort_by: "value",
      direction: "desc",
      collection_id: null,
      material_type: null,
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
        {
          kind: "materials",
          sort_by: "value",
          direction: "desc",
          collection_id: null,
          material_type: null,
          printer_id: null,
          width: 1,
        },
        {
          kind: "materials",
          sort_by: "value",
          direction: "desc",
          collection_id: null,
          material_type: null,
          printer_id: null,
          width: 1,
        },
      ],
      [{ ...trend, id: newPanelId([], () => 0) }],
      () => rolls.shift() ?? 0.9,
    );

    expect(new Set([trend.id, ...placed.map((panel) => panel.id)]).size).toBe(3);
  });
});

describe("measureValue", () => {
  it("keeps an unpriced period unknown", () => {
    expect(
      measureValue([row("2026-03", { total_cost: { value: null, n: 0 } })], "print_cost"),
    ).toBeNull();
  });

  it("counts a recorded zero cost", () => {
    expect(measureValue([row("2026-03", { total_cost: { value: 0, n: 1 } })], "print_cost")).toBe(
      0,
    );
  });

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
  it("distinguishes unpriced printers from printers with zero cost", () => {
    const costs = [
      row("2026-03", { total_cost: { value: null, n: 0 } }, [1, "Voron"]),
      row("2026-03", { total_cost: { value: 0, n: 1 } }, [2, "Ender"]),
    ];

    expect(printerValues(costs, "print_cost").map((printer) => printer.value)).toEqual([0, null]);
  });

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
  it("identifies the cost of filament in the trend title", () => {
    expect(panelTitle({ ...trend, measure: "print_cost" })).toBe("Filament cost by week");
  });

  it("names the measure with its grouping", () => {
    expect(panelTitle(trend)).toBe("Completed prints by week");
  });

  it("names failure causes alone", () => {
    expect(
      panelTitle({
        id: "x",
        kind: "failure_causes",
        sort_by: "value",
        direction: "desc",
        collection_id: null,
        material_type: null,
        printer_id: null,
        width: 1,
      }),
    ).toBe("Failure causes");
  });
});

describe("formatMeasure", () => {
  it.each([
    ["success_rate", 0.912, "91.2%"],
    ["print_hours", 12.34, "12.3 h"],
    ["print_hours", 57 / 3600, "57s"],
    ["print_hours", 0, "0 h"],
    ["filament_kg", 0.456, "456 g"],
    ["filament_kg", 0.00072, "0.72 g"],
    ["filament_kg", 1.456, "1.46 kg"],
    ["completed_prints", 42, "42"],
  ] as const)("shows %s as %s", (measure, value, shown) => {
    expect(formatMeasure(measure, value, null)).toBe(shown);
  });

  it("shows cost in the vault's currency", () => {
    expect(formatMeasure("print_cost", 12.5, "EUR")).toMatch(/12\.50/);
  });
});

describe("catalog subjects", () => {
  const scoped: TrendPanel = { ...trend, collection_id: 3, material_type: "PLA" };

  it("keeps every filter the new metric accepts", () => {
    expect(withSubject(scoped, "top_models")).toEqual({
      id: "a",
      width: 2,
      kind: "catalog",
      sort_by: "value",
      direction: "desc",
      metric: "top_models",
      printer_id: 4,
      collection_id: 3,
      material_type: "PLA",
    });
  });

  it("drops the filters the new metric cannot apply", () => {
    expect(withSubject(scoped, "library_growth")).toMatchObject({
      printer_id: null,
      collection_id: 3,
      material_type: null,
    });
  });

  it("returns from a catalog metric to a daily trend with its filters", () => {
    const catalog = withSubject(scoped, "reprint_rate");

    expect(withSubject(catalog, "failed_prints")).toMatchObject({
      kind: "trend",
      step: "day",
      printer_id: 4,
      collection_id: 3,
    });
  });

  it("offers a printer filter only where the metric has one", () => {
    expect(scopesOf(withSubject(trend, "unprinted_models"))).toEqual(["collection"]);
  });
});

describe("scope changes", () => {
  it("narrows a panel to a collection", () => {
    expect(withCollection(trend, 7)).toMatchObject({ collection_id: 7 });
  });

  it("narrows a panel to a material", () => {
    expect(withMaterial(trend, "PETG")).toMatchObject({ material_type: "PETG" });
  });

  it("ignores a material for a metric without one", () => {
    const growth = withSubject(trend, "library_growth");

    expect(withMaterial(growth, "PETG")).toBe(growth);
  });

  it("ignores a printer for a metric without one", () => {
    const unprinted = withSubject(trend, "unprinted_models");

    expect(withPrinter(unprinted, 4)).toBe(unprinted);
  });
});

describe("PANEL_TEMPLATES", () => {
  it("offers every catalog metric once", () => {
    const catalog = PANEL_TEMPLATES.flatMap((template) =>
      template.panel.kind === "catalog" ? [template.panel.metric] : [],
    );

    expect(new Set(catalog).size).toBe(catalog.length);
    expect(catalog).toHaveLength(20);
  });

  it("marks the administrators' fleet panels", () => {
    expect(
      PANEL_TEMPLATES.filter((template) => template.admin).map((template) => template.key),
    ).toEqual(["queue_wait", "dispatch_retries", "between_failures", "since_maintenance"]);
  });
});

describe("overview subjects", () => {
  it("keeps the printer when a panel becomes the period summary", () => {
    expect(withSubject(trend, "summary")).toEqual({
      id: "a",
      width: 2,
      kind: "summary",
      printer_id: 4,
      collection_id: null,
      material_type: null,
    });
  });

  it("drops the printer when a panel compares every printer with the fleet", () => {
    expect(withSubject(trend, "printers")).toEqual({
      id: "a",
      width: 2,
      kind: "printers",
      collection_id: null,
      material_type: null,
    });
  });

  it("narrows the fleet comparison only by collection or material", () => {
    expect(scopesOf(withSubject(trend, "printers"))).toEqual(["collection", "material"]);
  });
});

describe("list order", () => {
  const causes: DashboardPanel = {
    id: "c",
    kind: "failure_causes",
    sort_by: "name",
    direction: "asc",
    collection_id: null,
    material_type: null,
    printer_id: null,
    width: 1,
  };

  it("keeps a list's order when it switches to another list", () => {
    expect(orderOf(withSubject(causes, "top_models"))).toEqual({
      sort_by: "name",
      direction: "asc",
    });
  });

  it("starts a new list largest first", () => {
    expect(orderOf(withSubject(trend, "materials"))).toEqual({
      sort_by: "value",
      direction: "desc",
    });
  });

  it("has no order for a chart", () => {
    expect(orderOf(trend)).toBeNull();
  });

  it("ignores an order for a chart", () => {
    expect(withOrder(trend, { sort_by: "name", direction: "asc" })).toBe(trend);
  });
});
