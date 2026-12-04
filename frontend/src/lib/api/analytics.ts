import { getJson, jsonHeaders, requestApi } from "@/lib/api/request";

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
