/** Shipment failures, positions and posted amounts read the same in every shipment view. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  creditLineName,
  lotName,
  ordinalLabel,
  shipmentError,
  shipmentText,
  type ShipmentMessage,
} from "../presentation";
import { ShipmentStockError, type ShipmentAllocation } from "@/lib/api/shipments";
import { formatMinorMoney } from "@/lib/currency";
import { ApiError } from "@/lib/errors";

const posted = { positions: [], minor_units: "0", method: "quotient_remainder" } as const;
const allocation: ShipmentAllocation = {
  kind: "allocation",
  currency: "EUR",
  currency_exponent: 2,
  calculation_version: 1,
  allocation_version: 1,
  lots: [{ lot_id: 4, reference: "Lot A", version: 1, accepted_units: 2, total: "100" }],
  positions: [],
  manufacturing: { ...posted, positions: [] },
  lines: [
    {
      line_id: 3,
      line: { kind: "fixed", category: "packaging", label: "Box", amount: "1" },
      amount: "100",
      rounding_adjustment: "0",
      allocation: { ...posted, positions: [] },
    },
  ],
  total_minor_units: "200",
};

describe("shipment presentation", () => {
  const explained: [string, ShipmentMessage][] = [
    ["shipment_version_conflict", "stale"],
    ["shipment_invalid_state", "reopen"],
    ["shipment_preview_changed", "changed"],
    ["shipment_insufficient_stock", "stockError"],
    ["shipment_currency_mismatch", "currencyError"],
    ["shipment_lot_not_closed", "lotError"],
    ["shipment_lot_not_found", "lotError"],
    ["shipment_idempotency_conflict", "keyConflict"],
    ["shipment_invalid_return", "returnError"],
    ["shipment_invalid_credit", "creditError"],
    ["shipment_credit_exhausted", "creditError"],
    ["shipment_line_not_found", "creditError"],
    ["shipment_credit_precision", "creditPrecision"],
  ];

  it.each(explained)("explains %s", (code, key) => {
    expect(shipmentError(new ApiError(409, code, code))).toBe(shipmentText(key));
  });

  it("states the free stock behind a shortage", () => {
    const error = new ShipmentStockError({ requested: 5, free: 2 });
    expect(shipmentError(error)).toBe(
      `${shipmentText("stockError")} ${shipmentText("stockCapacity", { requested: 5, free: 2 })}`,
    );
  });

  it("separates a failed read, an invalid command, or any other failure", () => {
    const failure = new ApiError(500, "boom", "boom");
    expect(shipmentError(failure, true)).toBe(shipmentText("unavailable"));
    expect(shipmentError(new ApiError(422, "bad", "bad"))).toBe(shipmentText("invalid"));
    expect(shipmentError(failure)).toBe(shipmentText("failed"));
  });

  it("names one position or an inclusive range", () => {
    expect(ordinalLabel({ lot_id: 1, start: 3, end: 4 })).toBe(
      shipmentText("position", { start: 3, end: 3 }),
    );
    expect(ordinalLabel({ lot_id: 1, start: 3, end: 6 })).toBe(
      shipmentText("positions", { start: 3, end: 5 }),
    );
  });

  it("falls back to a placeholder for a lot outside the allocation", () => {
    expect(lotName(allocation, 4)).toBe("Lot A");
    expect(lotName(allocation, 9)).toBe(shipmentText("lotFallback", { number: 0 }));
  });

  it("formats posted minor units without a float", () => {
    const amount = (minor: string) =>
      formatMinorMoney(minor, allocation.currency, allocation.currency_exponent);
    expect(amount("123456")).toBe("1,234.56 EUR");
    expect(amount("-5")).toBe("-0.05 EUR");
    expect(amount("-12345")).toBe("-123.45 EUR");
  });

  it("names manufacturing, a known line, or a removed line", () => {
    expect(creditLineName(allocation, 0)).toBe(shipmentText("manufacturing"));
    expect(creditLineName(allocation, 3)).toBe("Box");
    expect(creditLineName(allocation, 8)).toBe(shipmentText("creditLine"));
  });
});
