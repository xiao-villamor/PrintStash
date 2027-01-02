import { materialReviewNotice } from "../attempts/material-review";
import type { CostLotCandidate, LotAttemptEvidence } from "@/lib/api/cost-lots";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { currentLocale, uiText, type MessageKey } from "@/lib/locale";
import { lotText, type LotMessage } from "./text";

const reasons: ReadonlyMap<string, LotMessage> = new Map([
  ["cost_lot_preview_changed", "stalePreview"],
  ["cost_lot_version_conflict", "stalePreview"],
  ["cost_lot_idempotency_conflict", "idempotencyConflict"],
  ["cost_lot_not_draft", "notDraft"],
  ["cost_lot_attempt_assigned", "attemptAssigned"],
  ["cost_lot_build_assigned", "buildAssigned"],
  ["cost_lot_attempts_required", "attemptsRequired"],
  ["cost_lot_attempt_unfinished", "attemptUnfinished"],
  ["cost_lot_build_selection_changed", "assemblyChanged"],
  ["cost_lot_build_components_unconfirmed", "assemblyUnconfirmed"],
  ["cost_lot_build_output_exceeded", "maxExceeded"],
  ["cost_lot_incomplete", "incomplete"],
  ["cost_lot_estimates_require_acceptance", "estimatesRequired"],
  ["cost_lot_currency_mismatch", "currencyMismatch"],
  ["cost_lot_attempt_cost_missing", "attemptCostMissing"],
  ["cost_lot_output_unconfirmed", "outputUnconfirmed"],
  ["cost_lot_multiple_products", "multipleProducts"],
  ["cost_lot_invalid_expenses", "invalidExpenses"],
  ["cost_lot_attempt_not_found", "attemptNotFound"],
  ["cost_lot_build_not_found", "buildNotFound"],
  ["currency", "missCurrency"],
  ["material", "missMaterial"],
  ["machine", "missMachine"],
  ["electricity", "missElectricity"],
  ["energy_review", "energyReview"],
  ["outcome", "outcome"],
  ["archived", "archivedCharge"],
]);

const states: ReadonlyMap<string, MessageKey> = new Map([
  ["queued", "Queued"],
  ["uploading", "Uploading"],
  ["started", "Started"],
  ["printing", "Printing"],
  ["paused", "Paused"],
  ["completed", "Completed"],
  ["cancelled", "Cancelled"],
  ["failed", "Failed"],
]);

export const finishedStates: ReadonlySet<string> = new Set(["completed", "cancelled", "failed"]);

export function quantity(value: number | null) {
  return value === null ? lotText("unavailable") : formatNumber(value);
}

export function date(value: string | null) {
  const instant = parseApiInstant(value);
  return instant
    ? new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium", timeStyle: "short" }).format(
        instant,
      )
    : lotText("unavailable");
}

/** The names an operator recognizes for one print, read live outside the receipt. */
export interface PrintNames {
  file: string;
  model: string;
  printer: string | null;
}

type Named = { model_name: string | null; printer_name: string | null } & (
  | { file_name: string }
  | { remote_filename: string }
);

export function printNames(item: Named): PrintNames {
  const path = "file_name" in item ? item.file_name : item.remote_filename;
  return {
    file: path.split("/").pop() || lotText("untitledPrint"),
    model: item.model_name ?? lotText("externalModel"),
    printer: item.printer_name,
  };
}

type Ending = Pick<CostLotCandidate | LotAttemptEvidence, "state" | "outcome_unknown">;

export function stateText({ state, outcome_unknown }: Ending) {
  if (outcome_unknown) return uiText("Print outcome unknown");
  const key = states.get(state);
  return key ? uiText(key) : state;
}

/** Model, printer, outcome, end time and plate, without internal identifiers. */
export function attemptFacts(item: CostLotCandidate | LotAttemptEvidence, names?: PrintNames) {
  return [
    names?.model ?? lotText("modelUnavailable"),
    ...(names?.printer ? [names.printer] : []),
    stateText(item),
    ...(item.finished_at === null ? [] : [date(item.finished_at)]),
    ...("plate_index" in item && item.plate_index !== null
      ? [lotText("plate", { plate: item.plate_index })]
      : []),
  ].join(" · ");
}

export function reason(code: string, fallback: LotMessage = "writeFailed") {
  return lotText(reasons.get(code) ?? fallback);
}

/** What a lot or a print still lacks, as a sentence; material review reads as on the print. */
export function missingText(code: string) {
  return materialReviewNotice([code])?.message ?? reason(code, "missing");
}

const STATE_TONE = { completed: "success", failed: "destructive", cancelled: "warning" } as const;

export function stateTone({ state, outcome_unknown }: Ending) {
  if (outcome_unknown) return "neutral";
  switch (state) {
    case "completed":
    case "failed":
    case "cancelled":
      return STATE_TONE[state];
    default:
      return "neutral";
  }
}
