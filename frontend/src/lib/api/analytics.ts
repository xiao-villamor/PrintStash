import { getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import type { CatalogMetric } from "@/lib/api/dashboards";

export type TelemetryRetention = { mode: "days"; days: number } | { mode: "forever" };
export type TelemetryRetentionSelection = TelemetryRetention | { mode: "inherit" };

export interface TelemetryRetentionSettings {
  effective: TelemetryRetention;
  inherited: TelemetryRetention;
  source: "default" | "environment" | "settings";
  selection: TelemetryRetentionSelection;
}

const retentionPath = "/api/v1/analytics/telemetry/retention";

export function getTelemetryRetention(signal: AbortSignal) {
  return getJson<TelemetryRetentionSettings>(retentionPath, { signal });
}

export function saveTelemetryRetention(
  selection: TelemetryRetentionSelection,
  expected: TelemetryRetentionSettings,
  confirmReduction: boolean,
) {
  return requestApi<TelemetryRetentionSettings>(retentionPath, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify({ selection, expected, confirm_reduction: confirmReduction }),
  });
}

export const TELEMETRY_INTERVALS = ["5s", "15s", "30s", "60s"] as const;
export type TelemetryInterval = (typeof TELEMETRY_INTERVALS)[number];

export interface TelemetrySamplingChoice {
  enabled: boolean;
  interval: TelemetryInterval;
}

export interface TelemetrySampling extends TelemetrySamplingChoice {
  source: "default" | "environment" | "settings";
  /** False when this deployment has no analytics store to sample into. */
  available: boolean;
}

const samplingPath = "/api/v1/analytics/telemetry/sampling";

export function getTelemetrySampling(signal: AbortSignal) {
  return getJson<TelemetrySampling>(samplingPath, { signal });
}

export function saveTelemetrySampling(choice: TelemetrySamplingChoice) {
  return requestApi<TelemetrySampling>(samplingPath, {
    method: "PUT",
    headers: jsonHeaders(),
    body: JSON.stringify(choice),
  });
}

export const TELEMETRY_STEPS = ["5s", "15s", "30s", "1m", "5m", "15m", "1h", "6h", "1d"] as const;
export type TelemetryStep = (typeof TELEMETRY_STEPS)[number];
export type TemperatureSensor = "nozzle" | "bed" | "chamber";
type SetpointSensor = "nozzle_target" | "bed_target";
type TelemetryName = TemperatureSensor | SetpointSensor | "fan" | "speed" | "progress";

export interface GaugeSeries {
  kind: "gauge";
  unit: "celsius";
  avg: (number | null)[];
  min: (number | null)[];
  max: (number | null)[];
  n: number[];
}

export interface LastSeries {
  kind: "last";
  unit: "percent";
  last: (number | null)[];
  n: number[];
}

export interface SetpointSeries {
  kind: "setpoint";
  unit: "celsius";
  last: (number | null)[];
  n: number[];
}

export interface TelemetrySeries {
  step: TelemetryStep;
  tier: "raw" | "1m" | "1h";
  from: string;
  to: string;
  tz: string;
  t: string[];
  series: Partial<
    Record<TemperatureSensor, GaugeSeries> &
      Record<SetpointSensor, SetpointSeries> &
      Record<"fan" | "speed" | "progress", LastSeries>
  >;
  coverage: { received: number; expected: number }[];
  partial_last: boolean;
  gaps: { from: string; to: string; reason: "offline" | "no_data" | "retention" }[];
  state: {
    printer_id: number;
    starts_at: string;
    ends_at: string;
    state: "printing" | "idle" | "paused" | "offline" | null;
  }[];
  retention_from: string | null;
  as_of: string;
  job: {
    id: number;
    started_at: string;
    finished_at: string | null;
    summary: {
      samples: number;
      missed_samples: number;
      nozzle_peak_c: number | null;
      nozzle_mean_c: number | null;
      bed_peak_c: number | null;
      bed_mean_c: number | null;
      chamber_peak_c: number | null;
      chamber_mean_c: number | null;
      nozzle_heatup_seconds: number | null;
      bed_heatup_seconds: number | null;
    } | null;
  } | null;
}

export interface TelemetryUnavailable {
  status: "unavailable";
  reason:
    | "disabled"
    | "rebuilding"
    | "dependency_unavailable"
    | "engine_unavailable"
    | "legacy_configuration"
    | "unsupported_topology"
    | "unsupported_cpu";
}

export type TelemetryRange =
  | { printerId: number; from: string; to: string }
  | { printerId: number; jobId: number };

export function getTelemetrySeries(
  range: TelemetryRange,
  series: readonly TelemetryName[],
  step: TelemetryStep | "auto",
  timezone: string,
  options?: GetJsonOptions & { cursor?: { at: string; step: TelemetryStep } },
) {
  const params = new URLSearchParams({
    printer_id: String(range.printerId),
    series: series.join(","),
    step,
    tz: timezone,
  });
  if ("jobId" in range) {
    params.set("job_id", String(range.jobId));
  } else {
    params.set("from", range.from);
    params.set("to", range.to);
  }
  if (options?.cursor) {
    params.set("since", options.cursor.at);
    params.set("since_step", options.cursor.step);
  }
  return getJson<TelemetrySeries | TelemetryUnavailable>(
    `/api/v1/analytics/series?${params}`,
    options,
  );
}

export type BusinessMetric =
  | "print_outcomes"
  | "monthly_printer_totals"
  | "print_hours"
  | "success_rate"
  | "print_cost"
  | "print_filament_kg"
  | "duration_accuracy"
  | "thermal_deviation"
  | "filament_accuracy"
  | "failed_waste";
export interface BusinessSeriesFilter {
  step: "day" | "week" | "month";
  timezone: string;
  weekStart: number;
  from?: string;
  to?: string;
  printer?: string;
  model?: string;
  collection?: string;
  material?: string;
  spoolFilamentId?: number;
  slicer?: string;
}
export interface BusinessMetricRow {
  keys: {
    bucket: string;
    sensor?: "nozzle" | "bed";
    material_type?: string;
    printer_id?: number | null;
    printer_name?: string | null;
  };
  n: number;
  values: Record<
    string,
    { value: number | null; n: number } | { numerator: number; denominator: number; n: number }
  >;
}
interface BusinessSeries {
  rows: BusinessMetricRow[];
}
export function getBusinessSeries(
  metric: BusinessMetric,
  filters: BusinessSeriesFilter,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({
    step: filters.step,
    tz: filters.timezone,
    week_start: String(filters.weekStart),
  });
  if (filters.from) params.set("from", filters.from);
  if (filters.to) params.set("to", filters.to);
  if (filters.printer) params.set("printer_id", filters.printer);
  if (filters.model) params.set("model_id", filters.model);
  if (filters.collection) params.set("collection_id", filters.collection);
  if (filters.material) params.set("material_type", filters.material);
  if (filters.spoolFilamentId !== undefined)
    params.set("spool_filament_id", String(filters.spoolFilamentId));
  if (filters.slicer) params.set("slicer_name", filters.slicer);
  return getJson<BusinessSeries | TelemetryUnavailable>(
    `/api/v1/analytics/metrics/${metric}/series?${params}`,
    { signal },
  );
}

export type ReportMetric =
  | "failures_by_category"
  | "failures_by_printer"
  | "material_consumption"
  | "monthly_printer_totals"
  | CatalogMetric;
export interface MetricReportRow {
  keys: Record<string, string | number | null>;
  n: number;
  values: BusinessMetricRow["values"];
}
/** Current names of the printers, Models and collections the rows group by, keyed by id. */
export interface MetricLabels {
  printers: Record<string, string>;
  models: Record<string, string>;
  collections: Record<string, string>;
}
/** The whole ranking that a cut report's rows lead, in the measure the metric ranks by. */
export interface RankingTotals {
  groups: number;
  total: number | null;
  largest: number | null;
}
export interface MetricReport {
  rows: MetricReportRow[];
  labels: MetricLabels;
  ranking?: RankingTotals | null;
}
/** The metrics with one group per Model or collection: as many as the library holds. */
export const RANKED_METRICS = [
  "top_models",
  "printed_revisions",
  "unprinted_models",
  "collection_totals",
] as const satisfies readonly ReportMetric[];
export type RankingSort = "name" | "completed" | "print_hours" | "total_cost";
/** The first `limit` groups in one order; the server sorts before it cuts. */
export interface RankingCut {
  limit: number;
  sortBy?: RankingSort;
  direction: "asc" | "desc";
}
export interface MetricReportFilter {
  from?: string;
  to?: string;
  printer?: string;
  collection?: string;
  material?: string;
}

/** One catalog metric over a period, grouped by its keys rather than by date. */
export function getMetricReport(
  metric: ReportMetric,
  filters: MetricReportFilter,
  signal: AbortSignal,
  cut?: RankingCut,
) {
  const params = new URLSearchParams();
  if (filters.from) params.set("from", filters.from);
  if (filters.to) params.set("to", filters.to);
  if (filters.printer) params.set("printer_id", filters.printer);
  if (filters.collection) params.set("collection_id", filters.collection);
  if (filters.material) params.set("material_type", filters.material);
  if (cut) {
    params.set("limit", String(cut.limit));
    if (cut.sortBy) params.set("sort_by", cut.sortBy);
    params.set("direction", cut.direction);
  }
  return getJson<MetricReport | TelemetryUnavailable>(
    `/api/v1/analytics/metrics/${metric}?${params}`,
    { signal },
  );
}

export type InsightSeriesMetric = BusinessMetric | "printer_utilization" | "spool_consumption";

export function getInsightSeries(
  metric: InsightSeriesMetric,
  id: number,
  observedThrough: string,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({
    insight_id: String(id),
    observed_through: observedThrough,
  });
  return getJson<{
    from: string;
    to: string;
    rows: (BusinessMetricRow & { values: { observation: BusinessMetricRow["values"][string] } })[];
  }>(`/api/v1/analytics/metrics/${metric}/series?${params}`, { signal });
}

export type FleetPeriod = "24h" | "7d";
export interface FleetHistory {
  starts_at: string;
  ends_at: string;
  t: string[];
  rows: {
    printer_id: number;
    name: string;
    utilization: { printing_seconds: number; available_seconds: number; rate: number | null }[];
    state: TelemetrySeries["state"];
  }[];
}
export function getFleetHistory(period: FleetPeriod, timezone: string, signal: AbortSignal) {
  const params = new URLSearchParams({ period, tz: timezone });
  return getJson<FleetHistory | TelemetryUnavailable>(`/api/v1/analytics/fleet/history?${params}`, {
    signal,
  });
}
