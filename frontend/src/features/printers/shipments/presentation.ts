import {
  ShipmentStockError,
  type ShipmentAllocation,
  type ShipmentRange,
} from "@/lib/api/shipments";
import { parseApiError } from "@/lib/errors";
import { type MessageKey, uiText, type MessageValues } from "@/lib/locale";

export type ShipmentMessage = {
  [K in MessageKey]: K extends `shipments.${infer Name}` ? Name : never;
}[MessageKey];
export function shipmentText(key: ShipmentMessage, values?: MessageValues) {
  return uiText(`shipments.${key}`, values);
}

export function shipmentError(error: Error | null, reading = false) {
  const api = parseApiError(error);
  switch (api.code) {
    case "shipment_version_conflict":
      return shipmentText("stale");
    case "shipment_invalid_state":
      return shipmentText("reopen");
    case "shipment_preview_changed":
      return shipmentText("changed");
    case "shipment_insufficient_stock": {
      const capacity = error instanceof ShipmentStockError ? error.capacity : null;
      return capacity
        ? `${shipmentText("stockError")} ${shipmentText("stockCapacity", capacity)}`
        : shipmentText("stockError");
    }
    case "shipment_currency_mismatch":
      return shipmentText("currencyError");
    case "shipment_lot_not_closed":
    case "shipment_lot_not_found":
      return shipmentText("lotError");
    case "shipment_idempotency_conflict":
      return shipmentText("keyConflict");
    case "shipment_invalid_return":
      return shipmentText("returnError");
    case "shipment_invalid_credit":
    case "shipment_credit_exhausted":
    case "shipment_line_not_found":
      return shipmentText("creditError");
    case "shipment_credit_precision":
      return shipmentText("creditPrecision");
    default:
      return shipmentText(reading ? "unavailable" : api.status === 422 ? "invalid" : "failed");
  }
}

export function exceedsStock(requested: number, free: number) {
  return Number.isSafeInteger(requested) && requested > free;
}

export function ordinalLabel({ start, end }: ShipmentRange) {
  return shipmentText(end === start + 1 ? "position" : "positions", { start, end: end - 1 });
}

export function lotName(allocation: ShipmentAllocation, id: number) {
  const index = allocation.lots.findIndex((lot) => lot.lot_id === id);
  return allocation.lots[index]?.reference ?? shipmentText("lotFallback", { number: index + 1 });
}

export function creditLineName(allocation: ShipmentAllocation, lineId: number) {
  return lineId === 0
    ? shipmentText("manufacturing")
    : (allocation.lines.find((line) => line.line_id === lineId)?.line.label ??
        shipmentText("creditLine"));
}
