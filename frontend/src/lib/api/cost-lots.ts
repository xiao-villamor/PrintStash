import { ApiError } from "@/lib/errors";
import type { PrintJobState } from "@/types";
import type { ExpenseLine } from "./attempt-receipts";
import { getJson, jsonHeaders, requestApi } from "./request";

export interface CostLotDraft {
  reference: string;
  currency: string;
  attempt_ids: number[];
  build_id: number | null;
  lot_lines: ExpenseLine[];
  piece_lines: ExpenseLine[];
}

export interface CostLotSummary {
  id: number;
  reference: string;
  currency: string;
  accepted_units: number;
  state: "draft" | "closed" | "archived";
  version: number;
  total: string | null;
  /** Closed lot total per accepted piece; null for drafts and loss lots. */
  cost_per_unit: string | null;
  /** Accepted pieces of a closed lot still free to ship; null for drafts. */
  available_units: number | null;
  build_id: number | null;
  closed_at: string | null;
  created_at: string;
}

/** Current names of a lot attempt. A null model is a print from outside the library. */
export interface LotAttemptLabel {
  attempt_id: number;
  model_name: string | null;
  printer_name: string | null;
  file_name: string;
}

export interface CostLotCandidate {
  id: number;
  historical_job_id: number;
  ordinal: number;
  model_id: number;
  model_name: string | null;
  remote_filename: string;
  printer_id: number | null;
  printer_name: string | null;
  state: string;
  outcome_unknown: boolean;
  finished_at: string | null;
  build_id: number | null;
}

export interface LotAttemptEvidence {
  attempt_id: number;
  historical_job_id: number;
  ordinal: number;
  model_id: number;
  file_id: number;
  printer_id: number | null;
  plate_index: number | null;
  state: PrintJobState;
  outcome_unknown: boolean;
  started_at: string | null;
  finished_at: string | null;
}

interface LotAssembly {
  build_id: number;
  version: number;
  requested_units: number;
  max_complete_units: number;
  components: {
    id: number;
    name: string;
    units_per_object: number;
    valid_units: number;
    attempts: {
      id: number;
      historical_job_id: number;
      planned_units: number;
      physical_attempt_id: number | null;
      version: number;
      valid_units: number | null;
      confirmed_at: string | null;
    }[];
  }[];
}

interface LotOutputEvidence {
  attempts: LotAttemptEvidence[];
  assembly: LotAssembly | null;
  blockers: string[];
}

interface LotOutput {
  produced_units: number;
  accepted_units: number;
}

interface LotConfirmation extends LotOutput {
  rejected_units: number;
  confirmed_by: number;
  confirmed_at: string;
  evidence: LotOutputEvidence;
}

export interface LotAttemptCharge {
  attempt_id: number;
  version: number;
  currency: string | null;
  total: string | null;
  estimated: boolean;
  missing: string[];
  breakdown: {
    material?: string | null;
    machine?: string | null;
    electricity?: string | null;
    expenses?: string;
    subtotal?: string | null;
    combined_machine?: boolean;
    lines?: (ExpenseLine & { total: string })[];
  };
}

export interface LotExpenseRead {
  line: ExpenseLine;
  amount: string | null;
}

export interface CostLotPreview {
  id: number;
  version: number;
  reference: string;
  currency: string;
  currency_exponent: number;
  calculation_version: number;
  allocation_version: number;
  allocation_method: string;
  preview_hash: string;
  evidence: LotOutputEvidence;
  output_confirmed: boolean;
  produced_units: number | null;
  accepted_units: number | null;
  rejected_units: number | null;
  attempts: LotAttemptCharge[];
  lot_lines: LotExpenseRead[];
  piece_lines: LotExpenseRead[];
  missing: string[];
  known_subtotal: string | null;
  total: string | null;
  estimated: boolean;
  loss: boolean;
  cost_per_unit: string | null;
  positions: { start: number; end: number; minor_units_per_position: string }[];
  posted_minor_units: string | null;
  rounding_adjustment: string | null;
}

export interface CostLotReceipt extends CostLotPreview {
  closed_by: number;
  closed_at: string;
  accepted_estimates: boolean;
}

export interface CostLot extends CostLotSummary, CostLotDraft {
  confirmation: LotConfirmation | null;
  receipt: CostLotReceipt | null;
  attempt_labels: LotAttemptLabel[];
}

type Page<T> = { items: T[]; next_cursor: number | null };
type Version = { version: number };
type ReviewVersion = Version & { preview_hash: string };

export type CostLotIntent =
  | { kind: "create"; body: CostLotDraft }
  | { kind: "edit"; id: number; body: Version & Partial<CostLotDraft> }
  | { kind: "confirm-output"; id: number; body: ReviewVersion & LotOutput }
  | { kind: "close"; id: number; body: ReviewVersion & { accept_estimates: boolean } }
  | { kind: "archive"; id: number; body: Version };

export type CostLotCommand = CostLotIntent & { key: string };

const path = "/api/v1/cost-lots";
export const COST_LOT_PAGE_SIZE = 50;
export const COST_LOT_ATTEMPT_LIMIT = 500;
export const COST_LOT_LINE_LIMIT = 100;

export function listCostLots(cursor: number, signal: AbortSignal) {
  return getJson<Page<CostLotSummary>>(`${path}?cursor=${cursor}&limit=${COST_LOT_PAGE_SIZE}`, {
    signal,
  });
}

export function listCostLotCandidates(
  cursor: number,
  search: string,
  lotId: number | null,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ cursor: String(cursor), limit: String(COST_LOT_PAGE_SIZE) });
  if (search) params.set("q", search);
  if (lotId !== null) params.set("lot_id", String(lotId));
  return getJson<Page<CostLotCandidate>>(`${path}/candidates?${params}`, { signal });
}

export function readCostLot(id: number, signal: AbortSignal) {
  return getJson<CostLot>(`${path}/${id}`, { signal });
}

export function previewCostLot(id: number, signal: AbortSignal) {
  return requestApi<CostLotPreview>(`${path}/${id}/preview`, {
    method: "POST",
    cache: "no-store",
    signal,
  });
}

export async function writeCostLot(command: CostLotCommand, signal: AbortSignal) {
  let target = command.kind === "create" ? path : `${path}/${command.id}`;
  if (command.kind !== "create" && command.kind !== "edit") target += `/${command.kind}`;
  try {
    return await requestApi<CostLot>(target, {
      method: command.kind === "edit" ? "PATCH" : "POST",
      headers: { ...jsonHeaders(), "Idempotency-Key": command.key },
      body: JSON.stringify(command.body),
      cache: "no-store",
      signal,
    });
  } catch (error) {
    // Validation replies can echo submitted private values.
    if (error instanceof ApiError) throw new ApiError(error.status, error.code, "");
    throw error;
  }
}
