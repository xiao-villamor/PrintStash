/** Findings about one printer read as one problem, headlined by its broadest comparison. */
import { describe, expect, it } from "vitest";

import type { ComparisonInsight, DurationInsight, OperationalInsight } from "@/lib/api/insights";
import { groupInsights, segmentLabel } from "@/lib/insight-groups";

let nextId = 1;

function rate(numerator: number, denominator: number) {
  const ci95: [number, number] = [0, 1];
  return { numerator, denominator, value: numerator / denominator, ci95 };
}

function comparison(override: Partial<ComparisonInsight> = {}): ComparisonInsight {
  return {
    id: nextId++,
    printer_id: 3,
    printer_name: "Ender",
    model_id: null,
    model_name: null,
    opened_at: "2026-03-01T00:00:00Z",
    observed_through: "2026-03-30T00:00:00Z",
    helpful: null,
    action: "open_printer",
    kind: "segment_failure",
    label: "Material · PLA",
    maintenance_window_id: null,
    observed_from: "2026-03-01T00:00:00Z",
    cohort: rate(10, 50),
    reference: rate(5, 100),
    q_value: 0.01,
    metric: "success_rate",
    ...override,
  };
}

function operational(override: Partial<OperationalInsight> = {}): OperationalInsight {
  return {
    id: nextId++,
    printer_id: null,
    printer_name: null,
    model_id: null,
    model_name: null,
    opened_at: "2026-03-01T00:00:00Z",
    observed_through: "2026-03-30T00:00:00Z",
    helpful: null,
    action: "open_spool",
    evidence: {
      kind: "spool_shortage",
      spool_id: 7,
      queued: 1,
      required_grams: 2,
      remaining_grams: 1,
    },
    ...override,
  };
}

function duration(override: Partial<DurationInsight> = {}): DurationInsight {
  return {
    id: nextId++,
    printer_id: 4,
    printer_name: "Voron",
    filament_profile_id: 5,
    filament_profile_name: "PLA",
    spool_filament_id: null,
    slicer_name: "Orca",
    direction: "slower",
    opened_at: "2026-03-01T00:00:00Z",
    observed_from: "2026-03-01T00:00:00Z",
    observed_through: "2026-03-30T00:00:00Z",
    duration_factor: 1.2,
    q_value: 0.01,
    cohort: rate(30, 40),
    reference: rate(4, 40),
    helpful: null,
    applied_factor: null,
    ...override,
  };
}

describe("groupInsights", () => {
  it("gathers every finding about one printer under it", () => {
    const groups = groupInsights([
      comparison({ label: "Material · PLA" }),
      duration(),
      comparison({ label: "Infill · 15.0" }),
      comparison({ kind: "model_failure", model_id: 8, model_name: "Benchy", label: "printer" }),
    ]);

    expect(groups.map(({ subject }) => subject)).toEqual([
      { kind: "printer", id: 3, name: "Ender" },
      { kind: "printer", id: 4, name: "Voron" },
    ]);
    expect(groups[0]?.findings).toHaveLength(3);
    expect(groups[0]?.settings).toBe(2);
  });

  it("headlines a printer with its comparison over the most prints", () => {
    const broad = comparison({ label: "Supports · false", cohort: rate(27, 120) });
    const [group] = groupInsights([
      comparison({ label: "Infill · 15.0", cohort: rate(13, 80) }),
      comparison({
        kind: "model_failure",
        label: "printer",
        cohort: rate(9, 30),
        reference: rate(0, 30),
      }),
      broad,
    ]);

    expect(group?.headline).toBe(broad);
  });

  it("headlines a printer with its comparison against the rest of the fleet", () => {
    const fleet = comparison({ kind: "printer_failure", label: "", cohort: rate(20, 60) });
    const [group] = groupInsights([
      comparison({ label: "Supports · false", cohort: rate(27, 120) }),
      fleet,
      comparison({ kind: "printer_degradation", label: "", cohort: rate(9, 30) }),
    ]);

    expect(group?.headline).toBe(fleet);
  });

  it("puts findings without a printer or model last, as the fleet", () => {
    const groups = groupInsights([operational(), comparison()]);

    expect(groups.map(({ subject }) => subject.kind)).toEqual(["printer", "fleet"]);
    expect(groups[1]?.headline).toBeNull();
  });

  it("orders a group's findings by how far they stand from their reference", () => {
    const [group] = groupInsights([
      comparison({ label: "Infill · 15.0", cohort: rate(10, 100) }),
      comparison({ label: "Supports · false", cohort: rate(40, 100) }),
    ]);

    expect(group?.findings.map((finding) => "label" in finding && finding.label)).toEqual([
      "Supports · false",
      "Infill · 15.0",
    ]);
  });
});

describe("segmentLabel", () => {
  it.each([
    ["Supports · false", "Supports", "Off"],
    ["Supports · true", "Supports", "On"],
    ["Layer height · 0.2", "Layer height", "0.2 mm"],
    ["Infill · 15.0", "Infill", "15%"],
    ["Filament profile · 101", "Filament profile", "#101"],
    ["Brand · Sunlu", "Brand", "Sunlu"],
  ])("reads %s", (label, dimension, value) => {
    expect(segmentLabel(label)).toEqual({ dimension, value });
  });

  it("keeps a label it does not know whole", () => {
    expect(segmentLabel("Nozzle · 0.6")).toEqual({ dimension: "Segment", value: "Nozzle · 0.6" });
  });
});
