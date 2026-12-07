/** Every catalog metric reads its report rows into a figure, a ranked list, names or months. */
import { describe, expect, it } from "vitest";

import type { MetricReportRow } from "@/lib/api/analytics";
import type { CatalogMetric } from "@/lib/api/dashboards";
import {
  CATALOG_METRICS,
  CATALOG_SPECS,
  catalogFigure,
  catalogList,
  catalogMonths,
  catalogNames,
  causeSource,
  failingPrinters,
  failureCauses,
  listScale,
  printerTotals,
} from "@/lib/catalog-panels";

function row(keys: MetricReportRow["keys"], values: MetricReportRow["values"]): MetricReportRow {
  return { keys, n: 1, values };
}

const ctx = {
  labels: {
    printers: { "1": "Voron", "2": "Ender" },
    models: { "5": "Benchy" },
    collections: { "3": "Brackets" },
  },
  currency: "EUR",
};

const value = (amount: number | null, n = 1) => ({ value: amount, n });
const rate = (numerator: number, denominator: number) => ({ numerator, denominator, n: 1 });

describe("the catalog panel registry", () => {
  it("lists every metric it can draw once", () => {
    expect([...CATALOG_METRICS].sort()).toEqual(Object.keys(CATALOG_SPECS).sort());
  });

  it("keeps the fleet metrics the server reserves for administrators", () => {
    expect(CATALOG_METRICS.filter((metric) => CATALOG_SPECS[metric].admin).sort()).toEqual([
      "between_failures",
      "dispatch_retries",
      "queue_wait",
      "since_maintenance",
    ]);
  });

  it.each([
    ["library_growth", ["collection"]],
    ["printer_utilization", ["printer"]],
    ["top_models", ["printer", "collection", "material"]],
  ] as const)("narrows %s only by the filters the server accepts", (metric, scopes) => {
    expect(CATALOG_SPECS[metric].scopes).toEqual(scopes);
  });
});

describe("catalogFigure", () => {
  it("pools the cost of every completed print", () => {
    const rows = [row({}, { cost_per_print: rate(30, 10) })];

    expect(catalogFigure("cost_per_completed_print", rows, ctx).shown).toMatch(/3\.00/);
  });

  it.each([
    ["reprint_rate", { reprint_rate: rate(3, 12) }, "25%"],
    ["filament_accuracy", { actual_to_estimated: rate(1014, 1000) }, "101.4%"],
  ] as const)("shows %s as a percentage", (metric, values, shown) => {
    expect(catalogFigure(metric, [row({}, values)], ctx).shown).toBe(shown);
  });

  it("totals all the waste, with its cost per currency", () => {
    const figure = catalogFigure(
      "failed_waste",
      [
        row(
          { waste_currency: "EUR" },
          {
            measured_grams: value(800),
            estimated_grams: value(47),
            recorded_cost: value(16),
            estimated_cost: value(null, 0),
          },
        ),
      ],
      ctx,
    );

    expect(figure.shown).toBe("847 g");
    expect(figure.detail).toMatch(/16\.00/);
  });

  it("has no figure without prints to measure", () => {
    expect(catalogFigure("reprint_rate", [], ctx)).toEqual({
      value: null,
      shown: "—",
      detail: null,
    });
  });
});

describe("catalogList", () => {
  it.each<[CatalogMetric, MetricReportRow, string, RegExp]>([
    [
      "effective_cost_per_kg",
      row({ material_type: "PETG", material_brand: "Sunlu" }, { cost_per_kg: rate(42, 2) }),
      "PETG · Sunlu",
      /21\.00.*\/kg/,
    ],
    [
      "queue_wait",
      row({ printer_id: 1 }, { p50_seconds: value(600), p95_seconds: value(1800) }),
      "Voron",
      /typical.*slow/,
    ],
    ["dispatch_retries", row({ printer_id: 2 }, { retries: value(7) }), "Ender", /^7$/],
    [
      "between_failures",
      row({ printer_id: 1 }, { mean_prints: value(6.7), mean_hours: value(8.7) }),
      "Voron",
      /6\.7 prints · 8\.7 h/,
    ],
    ["printer_utilization", row({ printer_id: 1 }, { utilization: rate(1, 4) }), "Voron", /^25%$/],
    [
      "since_maintenance",
      row(
        { printer_id: 1, category: "belts" },
        { print_hours: value(108), elapsed_hours: value(48) },
      ),
      "Voron · belts",
      /108 h printed · 2 d ago/,
    ],
    ["top_models", row({ model_id: 5 }, { completed: value(58) }), "Benchy", /^58$/],
    ["printed_revisions", row({ model_id: 5 }, { revisions: value(3) }), "Benchy", /^3$/],
    ["collection_totals", row({ collection_id: 3 }, { completed: value(54) }), "Brackets", /^54$/],
    [
      "spool_consumption",
      row({ spool_id: 1011 }, { filament_kg: value(0.22) }),
      "Spool #1011",
      /0\.22 kg/,
    ],
    [
      "thermal_stability",
      row({ printer_id: 1, material_type: "ASA", sensor: "bed" }, { stddev_c: value(0.4) }),
      "Voron · ASA · Bed",
      /±0\.4 °C/,
    ],
    [
      "thermal_deviation",
      row(
        { printer_id: 1, material_type: "ASA", sensor: "nozzle" },
        { mean_deviation_c: value(5) },
      ),
      "Voron · ASA · Nozzle",
      /\+5 °C/,
    ],
    [
      "heatup_time",
      row({ printer_id: 2, material_type: "PLA", sensor: "chamber" }, { mean_seconds: value(130) }),
      "Ender · PLA · Chamber",
      /2/,
    ],
    [
      "duration_accuracy",
      row(
        { printer_id: 1, slicer_name: "OrcaSlicer", spool_filament_id: 101 },
        { p50: value(0.96), p90: value(1) },
      ),
      "Voron · OrcaSlicer · #101",
      /× 0\.96/,
    ],
  ])("reads %s", (metric, source, label, shown) => {
    const [read] = catalogList(metric, [source], ctx);

    expect(read?.label).toBe(label);
    expect(read?.shown).toMatch(shown);
  });

  it("orders rows by their bar, largest first", () => {
    const rows = [
      row({ model_id: 5 }, { completed: value(2) }),
      row({ model_id: 6 }, { completed: value(9) }),
    ];

    expect(catalogList("top_models", rows, ctx).map((read) => read.value)).toEqual([9, 2]);
  });

  it("names a subject the report could not name as removed", () => {
    const [read] = catalogList("top_models", [row({ model_id: 99 }, { completed: value(1) })], ctx);

    expect(read?.label).toBe("Removed Model");
  });

  it("leaves out a group with nothing measured", () => {
    const rows = [row({ printer_id: 1, sensor: "bed" }, { mean_seconds: value(null, 0) })];

    expect(catalogList("heatup_time", rows, ctx)).toEqual([]);
  });

  it("measures how far the slicer was off, whichever way", () => {
    const rows = [
      row({ printer_id: 1 }, { p50: value(1.3) }),
      row({ printer_id: 2 }, { p50: value(0.6) }),
    ];

    expect(catalogList("duration_accuracy", rows, ctx).map((read) => read.label)).toEqual([
      expect.stringContaining("Ender"),
      expect.stringContaining("Voron"),
    ]);
  });

  it.each([
    [{ setting: "layer_height_mm", value: "0.28" }, "Voron · Layer height 0.28 mm"],
    [{ setting: "infill_percent", value: "15.0" }, "Voron · Infill 15%"],
    [{ setting: "supports", value: "true" }, "Voron · Supports on"],
    [{ setting: "filament_profile", value: "17" }, "Voron · Filament profile #17"],
    [{ setting: "bed_temperature_c", value: "60.0" }, "Voron · Bed temperature 60 °C"],
    [{ setting: "slicer", value: "OrcaSlicer" }, "Voron · Slicer OrcaSlicer"],
  ])("names a setting value with its unit (%#)", (keys, label) => {
    const [read] = catalogList(
      "failures_by_setting",
      [row({ printer_id: 1, ...keys }, { failure_rate: rate(1, 4) })],
      ctx,
    );

    expect(read?.label).toBe(label);
  });

  it("shows a setting's failure rate with its sample", () => {
    const rows = [
      row({ printer_id: 1, setting: "material", value: "PLA" }, { failure_rate: rate(1, 4) }),
      row({ printer_id: 1, setting: "material", value: "PETG" }, { failure_rate: rate(3, 3) }),
    ];

    expect(catalogList("failures_by_setting", rows, ctx).map((read) => read.shown)).toEqual([
      "100% · 3 of 3 prints",
      "25% · 1 of 4 prints",
    ]);
  });

  it("fills a failure rate bar against one", () => {
    expect(listScale("failures_by_setting")).toBe(1);
  });

  it("leaves out a setting value without a decided print", () => {
    const rows = [
      row({ printer_id: 1, setting: "material", value: "PLA" }, { failure_rate: rate(0, 0) }),
    ];

    expect(catalogList("failures_by_setting", rows, ctx)).toEqual([]);
  });

  it("links a Model row to its page", () => {
    const [read] = catalogList("top_models", [row({ model_id: 5 }, { completed: value(1) })], ctx);

    expect(read?.href).toBe("/models/5");
  });
});

describe("catalogNames", () => {
  it("names each unprinted Model with a link", () => {
    expect(catalogNames([row({ model_id: 5 }, { completed: value(0) })], ctx)).toEqual([
      { key: "5", label: "Benchy", href: "/models/5" },
    ]);
  });
});

describe("catalogMonths", () => {
  it("lists files added per month, oldest first", () => {
    const rows = [
      row({ bucket: "2026-12-01" }, { artifacts: value(29) }),
      row({ bucket: "2026-11-01" }, { artifacts: value(4) }),
    ];

    expect(catalogMonths(rows)).toEqual([
      { day: "2026-11-01", current: 4 },
      { day: "2026-12-01", current: 29 },
    ]);
  });
});

describe("printerTotals", () => {
  it("sums each printer's months, busiest first", () => {
    const rows = [
      row({ printer_id: 1 }, { completed: value(3), failed: value(1), filament_g: value(500) }),
      row({ printer_id: 2 }, { completed: value(8), failed: value(0), filament_g: value(900) }),
      row({ printer_id: 1 }, { completed: value(2), failed: value(0), filament_g: value(500) }),
    ];

    expect(printerTotals(rows)).toEqual([
      { id: "2", completed: 8, failed: 0, filamentKg: 0.9 },
      { id: "1", completed: 5, failed: 1, filamentKg: 1 },
    ]);
  });
});

describe("failureCauses", () => {
  const failed = (printer: number, category: string, count: number) =>
    row({ printer_id: printer, failure_category: category }, { failed: value(count) });

  it("totals each cause across printers, most common first", () => {
    const causes = failureCauses(
      [failed(1, "clog", 2), failed(2, "adhesion", 3), failed(1, "adhesion", 4)],
      { "1": "Voron", "2": "Ender" },
    );

    expect(causes.map((cause) => [cause.label, cause.count])).toEqual([
      ["Adhesion", 7],
      ["Nozzle clog", 2],
    ]);
  });

  it.each([
    [[failed(2, "clog", 3)], "Only Ender"],
    [[failed(2, "clog", 3), failed(1, "clog", 1)], "Mostly Ender · 3 of 4"],
    [[failed(2, "clog", 2), failed(1, "clog", 2)], "Across 2 printers"],
  ])("says where a cause comes from (%#)", (rows, source) => {
    const [cause] = failureCauses(rows, { "1": "Voron", "2": "Ender" });

    expect(cause && causeSource(cause)).toBe(source);
  });

  it("counts the printers that failed at all", () => {
    expect(
      failingPrinters([failed(1, "clog", 2), failed(2, "clog", 0), failed(1, "adhesion", 1)]),
    ).toBe(1);
  });
});
