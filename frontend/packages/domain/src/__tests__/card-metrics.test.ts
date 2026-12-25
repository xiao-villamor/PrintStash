/**
 * A stale metric leaves a blank slot on every card. Only complete selections
 * of known ids are usable, including saved selections with repeated metrics.
 */
import { describe, expect, it } from "vitest";
import {
  cardMetricsInDisplayOrder,
  DEFAULT_CARD_METRICS,
  parseCardMetrics,
  type CardMetrics,
} from "../card-metrics";

describe("parseCardMetrics", () => {
  it.each([
    { label: "custom", metrics: ["material", "slicer", "file_count"] },
    { label: "repeated", metrics: ["material", "slicer", "material"] },
  ])("keeps $label metrics in their saved slots", ({ metrics }) => {
    expect(parseCardMetrics(JSON.stringify(metrics))).toEqual(metrics);
  });

  it.each([
    { label: "absent", raw: null },
    { label: "empty", raw: "" },
    { label: "malformed", raw: "{" },
    { label: "non-array", raw: "{}" },
    { label: "short", raw: '["material","slicer"]' },
    { label: "long", raw: '["material","slicer","file_count","print_time"]' },
    { label: "unknown first id", raw: '["removed","material","slicer"]' },
    { label: "unknown second id", raw: '["material","removed","slicer"]' },
    { label: "unknown third id", raw: '["material","slicer","removed"]' },
  ])("returns an independent default for $label data", ({ raw }) => {
    const metrics = parseCardMetrics(raw);
    expect(metrics).toEqual(DEFAULT_CARD_METRICS);
    expect(metrics).not.toBe(DEFAULT_CARD_METRICS);
  });
});

describe("cardMetricsInDisplayOrder", () => {
  it("preserves the legacy default order on cards", () => {
    expect(cardMetricsInDisplayOrder(DEFAULT_CARD_METRICS)).toEqual([
      "print_time",
      "filament_weight",
      "layer_height",
    ]);
  });
  it("preserves a custom order", () => {
    const choice: CardMetrics = ["material", "slicer", "file_count"];
    expect(cardMetricsInDisplayOrder(choice)).toEqual(choice);
  });
});
