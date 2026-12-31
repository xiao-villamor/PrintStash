import { getJson, sendJson } from "./request";

export interface CostReference {
  currency: string;
  amount_per_hour: string;
}

interface HealthSettings {
  enabled: boolean;
  window_minutes: number;
}

interface MeasuredSettings extends HealthSettings {
  min_coverage_percent: number;
  threshold: number;
}

export type AlertSettings =
  | (HealthSettings & { kind: "credential" | "missing_data" })
  | (MeasuredSettings & { kind: "high_idle" })
  | (MeasuredSettings & { kind: "cost_deviation"; references: CostReference[] });

export type AlertKind = AlertSettings["kind"];

export interface AlertRule {
  settings: AlertSettings;
  version: number | null;
}

export interface EnergyAlertEpisode {
  kind: AlertKind;
  opened_at: string;
  recovered_at: string | null;
}

export interface EnergyAlertsRead {
  rules: AlertRule[];
  episodes: EnergyAlertEpisode[];
}

const path = (printerId: number) => `/api/v1/printers/${printerId}/energy-alerts`;

export function readEnergyAlerts(printerId: number, signal: AbortSignal) {
  return getJson<EnergyAlertsRead>(path(printerId), { signal });
}

export function saveEnergyAlert(printerId: number, rule: AlertRule) {
  return sendJson<AlertRule>(path(printerId), "PUT", {
    previous_version: rule.version,
    settings: rule.settings,
  });
}
