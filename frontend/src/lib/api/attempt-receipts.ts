import { ApiError } from "@/lib/errors";
import type { PrintJobState } from "@/types";
import { getJson, sendJson } from "./request";

import type { ExpenseLine } from "@/types/expenses";
export type { ExpenseCategory, ExpenseLine, ExpenseScope } from "@/types/expenses";
export interface ProductionAttempt {
  id: number;
  job_id: number;
  ordinal: number;
  printer_id: number | null;
  state: PrintJobState;
  started_at: string | null;
  finished_at: string | null;
  actual_duration_s: number | null;
  elapsed_known?: boolean;
  plate_index: number | null;
}

export type EnergySource =
  | "measured_counter"
  | "provider"
  | "estimated_counter"
  | "power"
  | "nominal"
  | "manual";

export interface AttemptEnergy {
  source: EnergySource | null;
  energy_mwh: number | null;
  estimated: boolean;
  requires_review: boolean;
  counter_mwh: number | null;
  power_mwh: number | null;
  counter_coverage: number | null;
  power_coverage: number | null;
  alternatives: Record<string, number>;
  diagnostics: string[];
}

interface ReceiptEnergy extends AttemptEnergy {
  evidence: { original?: AttemptEnergy };
  tariff_version: number | null;
  tariff_currency: string | null;
  tariff_amount: string | null;
}

export interface ManualAmounts {
  currency: string | null;
  material: string | null;
  machine: string | null;
  electricity: string | null;
}

export interface AttemptReceipt {
  attempt_id: number;
  version: number;
  receipt_id: number | null;
  previous_id: number | null;
  state: "provisional" | "closed" | "incomplete";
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
    energy_mwh?: number | null;
    lines?: (ExpenseLine & { total: string })[];
  };
  energy: ReceiptEnergy;
  energy_fields?: {
    key: string;
    provider: string;
    name: string;
    unit: string;
    energy_mwh: number;
  }[];
  manual: ManualAmounts;
  lines: ExpenseLine[];
  reason: string | null;
  preview_hash: string;
  created_at: string | null;
}

export interface ReceiptInput {
  version: number;
  preview_hash: string;
  lines?: ExpenseLine[] | null;
  manual?: Partial<ManualAmounts> | null;
  energy_field?: string;
  proposal_hash?: string;
  energy_kwh?: string | null;
  reason?: string | null;
  close?: boolean;
  archive?: boolean;
  accept_estimates?: boolean;
}

interface Page<T> {
  items: T[];
  next_cursor: number | null;
}

export const ATTEMPT_EXPENSE_LIMIT = 200;

function attemptPath(attemptId: number) {
  return `/api/v1/production-attempts/${attemptId}`;
}

function receiptPath(receiptId: number) {
  return `/api/v1/cost-receipts/${receiptId}`;
}

export function listProductionAttempts(jobId: number, cursor: number, signal: AbortSignal) {
  return getJson<Page<ProductionAttempt>>(`/api/v1/print-jobs/${jobId}/attempts?cursor=${cursor}`, {
    signal,
  });
}

export function readAttemptEnergy(attemptId: number, signal: AbortSignal) {
  return getJson<AttemptEnergy>(`${attemptPath(attemptId)}/energy`, { signal });
}

export function readAttemptProposal(attemptId: number, signal: AbortSignal) {
  return getJson<AttemptReceipt | null>(`${attemptPath(attemptId)}/proposal`, { signal });
}

export function readAttemptReceipt(attemptId: number, signal: AbortSignal) {
  return getJson<AttemptReceipt>(`${attemptPath(attemptId)}/cost`, { signal });
}

export function listReceiptRevisions(
  receiptId: number,
  cursor: number | null,
  signal: AbortSignal,
) {
  const page = cursor === null ? "" : `?cursor=${cursor}`;
  return getJson<Page<AttemptReceipt>>(`${receiptPath(receiptId)}/history${page}`, { signal });
}

export type ReceiptCommand = {
  target: { attemptId: number } | { receiptId: number };
  body: ReceiptInput;
  key: string;
};

export async function writeAttemptReceipt({ target, body, key }: ReceiptCommand) {
  const path =
    "attemptId" in target
      ? `${attemptPath(target.attemptId)}/reconcile`
      : `${receiptPath(target.receiptId)}/corrections`;
  try {
    return await sendJson<AttemptReceipt>(path, "POST", body, { "Idempotency-Key": key });
  } catch (error) {
    // Validation errors may echo submitted reasons and amounts. Mutation state
    // needs just the status and the semantic code, never the response body.
    if (error instanceof ApiError) throw new ApiError(error.status, error.code, "");
    throw error;
  }
}
