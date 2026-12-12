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
  ["material", "material"],
  ["machine", "machine"],
  ["electricity", "electricity"],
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

export function money(value: string | null | undefined, currency: string | null) {
  if (value == null) return lotText("unavailable");
  if (currency === null) return value;
  // Intl accepts decimal strings directly, preserving the six server digits.
  const formatter = new Intl.NumberFormat(currentLocale(), {
    style: "currency",
    currency,
    currencyDisplay: "code",
    maximumFractionDigits: 6,
  });
  // SAFETY: ECMA-402 accepts numeric strings; the TS declaration omits this overload.
  const formatDecimal = formatter.format as (value: string | number | bigint) => string;
  return formatDecimal(value);
}

export function date(value: string | null) {
  const instant = parseApiInstant(value);
  return instant
    ? new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium", timeStyle: "short" }).format(
        instant,
      )
    : lotText("unavailable");
}

export function attemptFacts(item: CostLotCandidate | LotAttemptEvidence) {
  const state = states.get(item.state);
  return [
    lotText("run", { job: item.historical_job_id, ordinal: item.ordinal }),
    lotText("model", { id: item.model_id }),
    state ? uiText(state) : item.state,
    ...(item.printer_id === null ? [] : [lotText("printer", { id: item.printer_id })]),
    ...(item.finished_at === null ? [] : [date(item.finished_at)]),
    ...("file_id" in item ? [lotText("file", { id: item.file_id })] : []),
    ...("plate_index" in item && item.plate_index !== null
      ? [lotText("plate", { plate: item.plate_index })]
      : []),
  ].join(" · ");
}

export function reason(code: string, fallback: LotMessage = "writeFailed") {
  return lotText(reasons.get(code) ?? fallback);
}
