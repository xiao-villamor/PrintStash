import { getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";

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

export const TELEMETRY_STEPS = ["5s", "15s", "30s", "1m", "5m", "15m", "1h", "6h", "1d"] as const;
export type TelemetryStep = (typeof TELEMETRY_STEPS)[number];
export type TemperatureSensor = "nozzle" | "bed" | "chamber";
type TelemetryName = TemperatureSensor | "fan" | "progress";

interface GaugeSeries {
  kind: "gauge";
  unit: "celsius";
  avg: (number | null)[];
  min: (number | null)[];
  max: (number | null)[];
  n: number[];
}

interface LastSeries {
  kind: "last";
  unit: "percent";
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
  series: Partial<Record<TemperatureSensor, GaugeSeries> & Record<"fan" | "progress", LastSeries>>;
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
}

interface TelemetryUnavailable {
  status: "unavailable";
  reason:
    | "disabled"
    | "rebuilding"
    | "dependency_unavailable"
    | "engine_unavailable"
    | "legacy_configuration"
    | "unsupported_topology";
}

export type TelemetryRange =
  | { printerId: number; from: string; to: string }
  | { printerId: number; jobId: number };

export function getTelemetrySeries(
  range: TelemetryRange,
  series: readonly TelemetryName[],
  step: TelemetryStep | "auto",
  timezone: string,
  options?: GetJsonOptions,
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
  return getJson<TelemetrySeries | TelemetryUnavailable>(
    `/api/v1/analytics/series?${params}`,
    options,
  );
}
