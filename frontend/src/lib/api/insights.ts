import { getJson, sendJson } from "@/lib/api/request";

interface InsightRate {
  numerator: number;
  denominator: number;
  value: number;
  ci95: [number, number];
}

export interface DurationInsight {
  id: number;
  printer_id: number;
  printer_name: string;
  filament_profile_id: number;
  filament_profile_name: string;
  spool_filament_id: number | null;
  slicer_name: string;
  direction: "slower" | "faster";
  opened_at: string;
  observed_from: string;
  observed_through: string;
  duration_factor: number;
  q_value: number;
  cohort: InsightRate;
  reference: InsightRate;
  helpful: boolean | null;
  applied_factor: number | null;
}

export type InsightFeedback = { opened_at: string } & (
  | { action: "dismiss" }
  | { action: "snooze"; days: number }
  | { action: "rate"; helpful: boolean }
);

const durationPath = "/api/v1/analytics/insights/duration";

export function getDurationInsights(
  scope: { printerId?: number; profileId?: number },
  signal: AbortSignal,
) {
  const query = new URLSearchParams();
  if (scope.printerId !== undefined) query.set("printer_id", String(scope.printerId));
  if (scope.profileId !== undefined) query.set("filament_profile_id", String(scope.profileId));
  return getJson<DurationInsight[]>(`${durationPath}?${query}`, { signal });
}

export function setInsightFeedback(id: number, feedback: InsightFeedback) {
  return sendJson<void>(`/api/v1/analytics/insights/${id}/feedback`, "PUT", feedback);
}

export function confirmDurationCorrection(id: number, observedThrough: string) {
  return sendJson<{ factor: number; observed_through: string; finding_id: number }>(
    `${durationPath}/${id}/correction`,
    "PUT",
    { observed_through: observedThrough, confirmed: true },
  );
}

export type ComparisonKind =
  | "segment_failure"
  | "temperature_failure"
  | "thermal_instability"
  | "filament_drift"
  | "maintenance_drift"
  | "printer_degradation"
  | "printer_failure"
  | "model_failure"
  | "filament_waste"
  | "cost_drift";
export type OperationalKind = "fleet_imbalance" | "spool_shortage";
export type InsightKind = "duration_drift" | ComparisonKind | OperationalKind;

type InsightAction =
  | "open_printer"
  | "open_model"
  | "create_maintenance"
  | "open_routing"
  | "open_spool";

interface Finding {
  id: number;
  printer_id: number | null;
  printer_name: string | null;
  model_id: number | null;
  model_name: string | null;
  opened_at: string;
  observed_through: string;
  helpful: boolean | null;
  action: InsightAction | null;
}

export interface ComparisonInsight extends Finding {
  kind: ComparisonKind;
  label: string;
  maintenance_window_id: number | null;
  observed_from: string;
  cohort: InsightRate;
  reference: InsightRate;
  q_value: number;
  metric:
    | "success_rate"
    | "thermal_deviation"
    | "filament_accuracy"
    | "print_cost"
    | "failed_waste";
}

export interface OperationalInsight extends Finding {
  evidence:
    | { kind: "fleet_imbalance"; queued: number; observed_idle_seconds: number }
    | {
        kind: "spool_shortage";
        spool_id: number;
        queued: number;
        required_grams: number;
        remaining_grams: number;
      };
}

export function getCatalogInsights(
  scope: { printerId?: number; modelId?: number },
  signal: AbortSignal,
) {
  const query = new URLSearchParams();
  if (scope.printerId !== undefined) query.set("printer_id", String(scope.printerId));
  if (scope.modelId !== undefined) query.set("model_id", String(scope.modelId));
  return getJson<(ComparisonInsight | OperationalInsight)[]>(
    `/api/v1/analytics/insights?${query}`,
    { signal },
  );
}

export function confirmMaintenanceWindow(
  id: number,
  body: { observed_through: string; starts_at: string; ends_at: string; confirmed: true },
) {
  return sendJson<{ id: number; printer_id: number }>(
    `/api/v1/analytics/insights/${id}/maintenance`,
    "PUT",
    body,
  );
}

export function getInsightSubscriptions(channelId: number, signal: AbortSignal) {
  return getJson<InsightKind[]>(`/api/v1/analytics/insight-subscriptions/${channelId}`, { signal });
}

export function saveInsightSubscription(channelId: number, kind: InsightKind, enabled: boolean) {
  return sendJson<void>(`/api/v1/analytics/insight-subscriptions/${channelId}/${kind}`, "PUT", {
    enabled,
  });
}
