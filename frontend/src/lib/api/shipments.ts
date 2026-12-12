import { ApiError } from "@/lib/errors";
import type { ExpenseLine } from "./attempt-receipts";
import { getJson, jsonHeaders, requestApi } from "./request";

export interface ShipmentDraft {
  reference: string | null;
  currency: string;
  items: { lot_id: number; quantity: number }[];
  lines: ExpenseLine[];
}

export interface ShipmentRange {
  lot_id: number;
  start: number;
  end: number;
}

export interface LotAvailability {
  lot_id: number;
  accepted: number;
  committed: number;
  reserved: number;
  shipped: number;
  returned_unusable: number;
  free: number;
}

export interface PostedAllocation {
  positions: (ShipmentRange & { minor_units_per_position: string })[];
  minor_units: string;
  method: "quotient_remainder" | "original_balance";
}

export interface ShipmentAllocation {
  kind: "allocation";
  currency: string;
  currency_exponent: number;
  calculation_version: number;
  allocation_version: number;
  lots: {
    lot_id: number;
    reference: string;
    version: number;
    accepted_units: number;
    total: string;
  }[];
  positions: ShipmentRange[];
  manufacturing: PostedAllocation;
  lines: {
    line_id: number;
    line: ExpenseLine;
    amount: string;
    rounding_adjustment: string;
    allocation: PostedAllocation;
  }[];
  total_minor_units: string;
}

export interface ReturnEffect {
  kind: "return";
  returned: ShipmentRange[];
  restocked: ShipmentRange[];
}

export interface CreditEffect {
  kind: "credit";
  credits: { line_id: number; allocation: PostedAllocation }[];
}

export interface ShipmentPreview {
  id: number;
  version: number;
  effect: ShipmentAllocation | ReturnEffect | CreditEffect;
  availability: LotAvailability[];
  preview_hash: string;
}

export interface ShipmentSummary {
  id: number;
  version: number;
  state: "draft" | "reserved" | "dispatched" | "cancelled";
  reference: string | null;
  currency: string;
  created_at: string;
  dispatched_at: string | null;
}

export interface ShipmentRead extends ShipmentSummary, ShipmentDraft {
  receipt: { issued_version: number; preview_hash: string; allocation: ShipmentAllocation } | null;
  change: {
    operation:
      | "create"
      | "patch"
      | "reserve"
      | "dispatch"
      | "cancel"
      | "return"
      | "replace"
      | "credit";
    actor_id: number;
    created_at: string;
    previous_version: number | null;
    reason: string | null;
    adjustment: ReturnEffect | CreditEffect | null;
  };
  credited_minor_units: string;
}

type Page<T> = { items: T[]; next_cursor: number | null };
type Version = { version: number };
type Confirmation = Version & { preview_hash: string };

export type ShipmentCorrection =
  | { kind: "replace"; reason: string; draft: ShipmentDraft }
  | { kind: "return"; reason: string; returned: ShipmentRange[]; restocked: ShipmentRange[] }
  | {
      kind: "credit";
      reason: string;
      credits: { line_id: number; positions: ShipmentRange[]; amount?: string }[];
    };

export type ShipmentIntent =
  | { kind: "create"; body: ShipmentDraft }
  | { kind: "edit"; id: number; body: Version & Partial<ShipmentDraft> }
  | { kind: "cancel"; id: number; body: Version }
  | { kind: "reserve" | "dispatch"; id: number; body: Confirmation }
  | {
      kind: "return";
      id: number;
      body: Confirmation & Extract<ShipmentCorrection, { kind: "return" }>;
    }
  | {
      kind: "corrections";
      id: number;
      body: Confirmation & Exclude<ShipmentCorrection, { kind: "return" }>;
    };

export type ShipmentCommand = ShipmentIntent & { key: string };

const path = "/api/v1/shipments";

export function listShipments(cursor: number, signal: AbortSignal) {
  return getJson<Page<ShipmentSummary>>(`${path}?cursor=${cursor}`, { signal });
}

export function readShipment(id: number, signal: AbortSignal) {
  return getJson<ShipmentRead>(`${path}/${id}`, { signal });
}

export function listShipmentHistory(id: number, cursor: number, signal: AbortSignal) {
  return getJson<Page<ShipmentRead>>(`${path}/${id}/history?cursor=${cursor}`, { signal });
}

export function readLotAvailability(id: number, signal: AbortSignal) {
  return getJson<LotAvailability>(`${path}/availability?lot_id=${id}`, { signal });
}

export function previewShipment(id: number, body: ShipmentCorrection | null, signal: AbortSignal) {
  return privatePost<ShipmentPreview>(`${path}/${id}/preview`, "POST", body, signal);
}

export function writeShipment(command: ShipmentCommand, signal: AbortSignal) {
  let target = command.kind === "create" ? path : `${path}/${command.id}`;
  if (command.kind !== "create" && command.kind !== "edit") target += `/${command.kind}`;
  return privatePost<ShipmentRead>(
    target,
    command.kind === "edit" ? "PATCH" : "POST",
    command.body,
    signal,
    command.key,
  );
}

type ShipmentPayload = ShipmentIntent["body"] | ShipmentCorrection | null;

async function privatePost<T>(
  target: string,
  method: "POST" | "PATCH",
  body: ShipmentPayload,
  signal: AbortSignal,
  key?: string,
) {
  try {
    const headers = jsonHeaders();
    if (key) headers["Idempotency-Key"] = key;
    return await requestApi<T>(target, {
      method,
      headers,
      body: body === null ? undefined : JSON.stringify(body),
      signal,
      cache: "no-store",
    });
  } catch (error) {
    // Validation replies can echo submitted private values.
    if (error instanceof ApiError) {
      const capacity = stockCapacity(error);
      if (capacity) throw new ShipmentStockError(capacity);
      throw new ApiError(error.status, error.code, "", error.requestId);
    }
    throw error;
  }
}

export class ShipmentStockError extends ApiError {
  constructor(readonly capacity: { requested: number; free: number }) {
    super(409, "shipment_insufficient_stock", "");
  }
}

function stockCapacity(error: ApiError) {
  if (error.code !== "shipment_insufficient_stock") return null;
  try {
    const decoded: { capacity?: { requested?: number; free?: number } } = JSON.parse(error.detail);
    const requested = decoded.capacity?.requested;
    const free = decoded.capacity?.free;
    if (
      requested !== undefined &&
      free !== undefined &&
      Number.isSafeInteger(requested) &&
      requested > 0 &&
      Number.isSafeInteger(free) &&
      free >= 0
    )
      return { requested, free };
  } catch {
    // Older responses may omit the structured capacity details.
  }
  return null;
}
