/** Receipt and energy details name every recorded fact and say plainly what is missing. */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { AttemptEnergy, AttemptReceipt } from "@/lib/api/attempt-receipts";
import { EnergyDetails, ReceiptDetails } from "../details";

const unrecorded: AttemptEnergy = {
  source: null,
  energy_mwh: null,
  estimated: false,
  requires_review: false,
  counter_mwh: 2_000_000,
  power_mwh: null,
  counter_coverage: null,
  power_coverage: null,
  alternatives: { future_source: 100_000 },
  diagnostics: ["future_diagnostic"],
};

const receipt: AttemptReceipt = {
  attempt_id: 41,
  version: 2,
  receipt_id: 31,
  previous_id: 30,
  state: "closed",
  currency: "EUR",
  total: "3.500000",
  estimated: false,
  missing: ["future_part"],
  breakdown: {
    material: "1.000000",
    machine: "2.000000",
    electricity: "0.250000",
    expenses: "0.250000",
    subtotal: "3.500000",
    lines: [
      { kind: "fixed", label: "Glue", category: "consumable", amount: "0.25", total: "0.250000" },
    ],
  },
  energy: {
    ...unrecorded,
    source: "manual",
    energy_mwh: 1_000_000,
    alternatives: {},
    diagnostics: [],
    counter_mwh: null,
    evidence: { original: unrecorded },
    tariff_version: 4,
    tariff_currency: "EUR",
    tariff_amount: "0.250000",
  },
  manual: { currency: null, material: "1.000000", machine: null, electricity: null },
  lines: [{ kind: "fixed", label: "Glue", category: "consumable", amount: "0.25" }],
  reason: "Meter log",
  preview_hash: "a".repeat(64),
  created_at: "2026-06-03T10:15:00Z",
};

function fact(label: string) {
  return screen.getByText(label, { selector: "dt" }).nextElementSibling;
}

describe("EnergyDetails", () => {
  it("marks energy that was not recorded", () => {
    render(<EnergyDetails energy={unrecorded} />);
    expect(fact("Energy used")).toHaveTextContent("Not recorded");
    expect(fact("Source")).toHaveTextContent("Not recorded");
    expect(fact("Counter coverage")).toHaveTextContent("Not recorded");
  });

  it("lists unknown alternatives or diagnostics by their codes", () => {
    render(<EnergyDetails energy={unrecorded} />);
    expect(fact("Counter reading")).toHaveTextContent("2.000 kWh");
    expect(fact("future_source")).toHaveTextContent("0.100 kWh");
    expect(screen.getByText("future_diagnostic")).toBeInTheDocument();
  });

  it("marks a previous reading without a source", () => {
    render(<EnergyDetails energy={{ ...unrecorded, source: "manual" }} previous={unrecorded} />);
    expect(fact("Previous energy reading")).toHaveTextContent("Not recorded");
    expect(fact("Previous energy source")).toHaveTextContent("Not recorded");
  });
});

describe("ReceiptDetails", () => {
  it("records the manual amounts, tariff revision, reason", () => {
    render(<ReceiptDetails receipt={receipt} />);
    expect(fact("Material")).toHaveTextContent("Manual");
    expect(fact("Tariff revision")).toHaveTextContent("4");
    expect(fact("Reason")).toHaveTextContent("Meter log");
  });

  it("names an unknown missing part by its code", () => {
    render(<ReceiptDetails receipt={receipt} />);
    expect(screen.getByText("Missing or unresolved").parentElement).toHaveTextContent(
      "future_part",
    );
  });

  it("lists each extra expense with its total", () => {
    render(<ReceiptDetails receipt={receipt} />);
    const list = within(screen.getByRole("list"));
    expect(list.getByText("Glue")).toBeVisible();
    expect(list.getByText(/0\.25/)).toBeVisible();
  });
});
