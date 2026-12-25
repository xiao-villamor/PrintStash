/** An expense draft keeps catalog references and manual lines, and saves only valid amounts. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  expenseDraft,
  selectionsFor,
  usageFor,
  validExpenseDraft,
  validExpenseLine,
} from "../draft";
import type { ExpenseCopy } from "@/lib/api/expense-catalog";
import type { ExpenseLine } from "../../expense-lines";

const fixed: ExpenseLine = { category: "labor", label: "Setup", kind: "fixed", amount: "10" };
const unit: ExpenseLine = {
  category: "packaging",
  label: "Bag",
  kind: "unit",
  quantity: "2",
  unit: "bag",
  indivisible: true,
  unit_price: "0.25",
};
const duration: ExpenseLine = {
  category: "labor",
  label: "Sanding",
  kind: "duration",
  minutes: "30",
  hourly_rate: "20",
};
const percentage: ExpenseLine = {
  category: "commission",
  label: "Marketplace",
  kind: "percentage",
  rate: "0.1",
  base_amount: "50",
};

const copy = { currency: "EUR", effective_at: "2026-01-01T00:00:00Z", actor_id: 1, note: null };

describe("expense draft", () => {
  it("carries the usage each line kind varies", () => {
    expect(usageFor(fixed)).toBeUndefined();
    expect(usageFor(unit)).toEqual({ kind: "unit", quantity: "2" });
    expect(usageFor(duration)).toEqual({ kind: "duration", minutes: "30" });
    expect(usageFor(percentage)).toEqual({ kind: "percentage", base_amount: "50" });
  });

  it("starts from saved catalog copies with manual lines", () => {
    const copies: ExpenseCopy[] = [
      { ...copy, scope: "lot", line: unit, source: "catalog", item_id: 7, version: 2 },
      { ...copy, scope: "piece", line: fixed, source: "manual" },
    ];
    const draft = expenseDraft(copies);
    expect(draft.selected.map(({ selection }) => selection)).toEqual([
      {
        source: "catalog",
        scope: "lot",
        item_id: 7,
        version: 2,
        usage: { kind: "unit", quantity: "2" },
        note: null,
        external_reference: undefined,
      },
      { source: "manual", scope: "piece", line: fixed, note: null, external_reference: undefined },
    ]);
    expect(expenseDraft().selected).toEqual([]);
  });

  it("appends manual lines for the requested scopes only", () => {
    const draft = { selected: [], manual: { lot: [fixed], attempt: [duration] } };
    expect(selectionsFor(draft, ["lot", "piece"])).toEqual([
      { source: "manual", scope: "lot", line: fixed },
    ]);
  });

  const invalid: [string, ExpenseLine][] = [
    ["blank label", { ...fixed, label: " " }],
    ["long label", { ...fixed, label: "x".repeat(201) }],
    ["fixed amount", { ...fixed, amount: "1.1234567" }],
    ["unit name", { ...unit, unit: " " }],
    ["unit price", { ...unit, unit_price: "-1" }],
    ["zero quantity", { ...unit, quantity: "0" }],
    ["split indivisible unit", { ...unit, quantity: "1.5" }],
    ["zero minutes", { ...duration, minutes: "0" }],
    ["hourly rate", { ...duration, hourly_rate: "x" }],
    ["rate above one", { ...percentage, rate: "1.5" }],
    ["base amount", { ...percentage, base_amount: "" }],
  ];

  it.each(invalid)("refuses a %s", (_case, line) => {
    expect(validExpenseLine(line)).toBe(false);
  });

  it("accepts every complete line kind", () => {
    for (const line of [
      fixed,
      unit,
      { ...unit, indivisible: false, quantity: "1.5" },
      duration,
      percentage,
    ])
      expect(validExpenseLine(line)).toBe(true);
  });

  it("validates every line of a selection", () => {
    const valid = { selected: [], manual: { lot: [fixed] } };
    expect(validExpenseDraft(valid)).toBe(true);
    expect(validExpenseDraft({ ...valid, manual: { lot: [{ ...fixed, amount: "" }] } })).toBe(
      false,
    );
  });
});
