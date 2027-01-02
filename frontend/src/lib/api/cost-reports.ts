import type { EnergySource } from "./attempt-receipts";
import type { ExpensePeriod } from "./expense-catalog";
import { expectOk, getJson, requestApi } from "./request";

const path = "/api/v1/cost-reports";
export const COST_REPORT_MAX_DAYS = 93;

export interface ReportFilters {
  currency: string;
  start: string;
  end: string;
  timezone: string;
}

export interface ReportCut extends ReportFilters {
  as_of: string;
}

export interface CountCoverage {
  n: number;
  eligible: number;
}

export interface TimeCoverage {
  observed_seconds: string | null;
  possible_seconds: string | null;
  attempts: CountCoverage;
}

export interface EnergyTotal {
  known_kwh: string | null;
  complete_kwh: string | null;
  measured_kwh: string | null;
  estimated_kwh: string | null;
  manual_kwh: string | null;
  coverage: CountCoverage;
  pending_review: number;
  by_source: Partial<Record<EnergySource, string>>;
}

export interface AttemptTotals {
  energy: EnergyTotal;
  counter_coverage: TimeCoverage;
  power_coverage: TimeCoverage;
  known_cost: string | null;
  cost_coverage: CountCoverage;
  material_cost: string | null;
  material_coverage: CountCoverage;
}

export interface ManufacturingTotals {
  lot_count: number;
  produced_units: string;
  accepted_units: string;
  rejected_units: string;
  technical_cost: string | null;
  by_category: Record<string, string>;
  loss_lot_count: number;
  loss_lot_cost: string | null;
  failed_attempt_cost: string | null;
  failed_attempt_count: number;
  energy: EnergyTotal;
  kwh_per_accepted_unit: string | null;
}

export interface DeliveredTotals {
  shipments: number;
  units: string;
  posted_cost: string | null;
  by_category: Record<string, string>;
}

export interface LedgerTotal {
  entry_count: number;
  technical_amount: string | null;
  posted_amount: string | null;
  unknown_entries: number;
}

export type LedgerKind = "attempt" | "lot" | "piece" | "shipment" | "period" | "credit";

const OUTCOMES = ["completed", "failed", "cancelled", "unknown"] as const;
export type ReportOutcome = (typeof OUTCOMES)[number];

/** The outcomes a report lists. An unknown one is an exception, shown when it happened. */
export function listedOutcomes({ by_outcome }: Pick<ReportTotals, "by_outcome">) {
  return OUTCOMES.filter(
    (outcome) => outcome !== "unknown" || by_outcome.unknown.cost_coverage.eligible > 0,
  );
}

export interface ReportTotals {
  attempts: AttemptTotals;
  by_outcome: Record<ReportOutcome, AttemptTotals>;
  manufacturing: ManufacturingTotals;
  delivered: DeliveredTotals;
  adjustments: LedgerTotal;
  returned_units: string;
  restocked_units: string;
  period_expenses: LedgerTotal;
  ledger: Partial<Record<LedgerKind, LedgerTotal>>;
}

export interface ReportDay extends ReportTotals {
  day: string;
}

export interface AttemptReference {
  attempt_id: number;
  job_id: number | null;
  historical_job_id: number;
  receipt_id: number | null;
  receipt_version: number | null;
}

export interface AttemptReport extends AttemptReference {
  printer_id: number | null;
  state: ReportOutcome;
  started_at: string | null;
  finished_at: string;
  receipt_state: "provisional" | "closed" | "incomplete" | null;
  currency: string | null;
  known_cost: string | null;
  complete_cost: string | null;
  material_cost: string | null;
  estimated_cost: boolean;
  missing: string[];
  energy_kwh: string | null;
  energy_source: EnergySource | null;
  energy_estimated: boolean;
  energy_requires_review: boolean;
  possible_seconds: string | null;
  counter_seconds: string | null;
  power_seconds: string | null;
  tariff_version: number | null;
}

export interface LotReport {
  lot_id: number;
  receipt_version: number;
  closed_at: string;
  attempts: AttemptReference[];
  totals: ManufacturingTotals;
}

export interface DeliveredLot {
  lot_id: number;
  receipt_version: number;
  units: string;
  posted_cost: string;
  by_category: Record<string, string>;
}

export interface ShipmentReport {
  shipment_id: number;
  dispatch_version: number;
  allocation_version: number;
  issued_version: number;
  dispatched_at: string;
  totals: DeliveredTotals;
  lots: DeliveredLot[];
}

export interface AdjustmentReference {
  shipment_id: number;
  revision: number;
  kind: "credit" | "return";
  effective_at: string;
  posted_amount: string | null;
  returned_units: string;
  restocked_units: string;
}

export interface PeriodReference {
  period_id: number;
  effective_at: string;
  technical_amount: string;
}

export interface CostReport {
  schema_version: 1;
  cut: ReportCut;
  limits: {
    max_days: number;
    max_source_rows: number;
    max_detail_rows: number;
    max_readings: number;
    max_export_bytes: number;
  };
  totals: ReportTotals;
  days: ReportDay[];
  attempts: AttemptReport[];
  lots: LotReport[];
  shipments: ShipmentReport[];
  adjustments: AdjustmentReference[];
  periods: PeriodReference[];
}

function parameters({ currency, start, end, timezone }: ReportFilters) {
  return new URLSearchParams({ currency, start, end, timezone });
}

/** The report over `filters`, as it is now or as it was at `asOf`. */
export function readCostReport(
  filters: ReportFilters,
  signal: AbortSignal,
  asOf: string | null = null,
) {
  const params = parameters(filters);
  if (asOf !== null) params.set("as_of", asOf);
  return getJson<CostReport>(`${path}?${params}`, { signal });
}

/** What the lots lost: those with no accepted unit, plus failed or cancelled attempts. */
export function lossCost({
  loss_lot_cost: lots,
  failed_attempt_cost: attempts,
}: ManufacturingTotals) {
  if (lots === null) return attempts;
  if (attempts === null) return lots;
  return String(Number(lots) + Number(attempts));
}

export function readCostReportExport(cut: ReportCut, signal: AbortSignal) {
  const params = parameters(cut);
  // Preserve the wire timestamp, including submillisecond precision.
  params.set("as_of", cut.as_of);
  return requestApi(
    `${path}/export?${params}`,
    { signal, cache: "no-store" },
    async (response, session) => {
      await expectOk(response, session);
      return response.blob();
    },
  );
}

export function readReportPeriod(id: number, signal: AbortSignal) {
  return getJson<ExpensePeriod>(`/api/v1/expense-periods/${id}`, { signal });
}
