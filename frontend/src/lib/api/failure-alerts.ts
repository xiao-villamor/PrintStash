import { getJson, requestApi, sendJson } from "@/lib/api/request";

export type DetectorProblem =
  | "address_not_allowed"
  | "unreachable"
  | "timeout"
  | "unauthorized"
  | "photo_unreachable"
  | "unexpected_answer";

export interface FailureDetector {
  url: string;
  photo_base_url: string;
  has_access_token: boolean;
  problem: DetectorProblem | null;
  checked_at: string | null;
}

export interface FailureDetectorState {
  detector: FailureDetector | null;
  public_url: string | null;
}

/** Without `access_token` the server keeps the one saved for the same address. */
export interface FailureDetectorDraft {
  url: string;
  photo_base_url: string;
  access_token?: string;
}

export const FAILURE_SENSITIVITIES = ["low", "normal", "high"] as const;
export type FailureSensitivity = (typeof FAILURE_SENSITIVITIES)[number];

export type FailureWatchStatus =
  | "not_configured"
  | "off"
  | "idle"
  | "starting"
  | "watching"
  | "paused"
  | "no_camera"
  | "camera_unavailable"
  | "detector_unavailable"
  | "delayed";

export interface FailureAlert {
  id: number;
  job_id: number;
  raised_at: string;
  photo_id: number | null;
}

export interface FailureAlertChoice {
  enabled: boolean;
  sensitivity: FailureSensitivity;
}

export interface PrinterFailureAlerts extends FailureAlertChoice {
  status: FailureWatchStatus;
  checked_at: string | null;
  alert: FailureAlert | null;
}

const DETECTOR = "/api/v1/failure-detector";
const printerPath = (printer: number) => `/api/v1/printers/${printer}/failure-alerts`;

export function getFailureDetector(signal?: AbortSignal) {
  return getJson<FailureDetectorState>(DETECTOR, { signal });
}

export function saveFailureDetector(draft: FailureDetectorDraft) {
  return sendJson<FailureDetectorState>(DETECTOR, "PUT", draft);
}

export function removeFailureDetector() {
  return requestApi<void>(DETECTOR, { method: "DELETE" });
}

export function testFailureDetector(draft: FailureDetectorDraft) {
  return sendJson<{ problem: DetectorProblem | null }>(`${DETECTOR}/test`, "POST", draft);
}

export function getPrinterFailureAlerts(printer: number, signal?: AbortSignal) {
  return getJson<PrinterFailureAlerts>(printerPath(printer), { signal });
}

export function savePrinterFailureAlerts(printer: number, choice: FailureAlertChoice) {
  return sendJson<PrinterFailureAlerts>(printerPath(printer), "PUT", choice);
}

export function dismissFailureAlert(printer: number, alert: number) {
  return requestApi<PrinterFailureAlerts>(`${printerPath(printer)}/${alert}/dismiss`, {
    method: "POST",
  });
}

export function failureAlertPhotoPath(printer: number, job: number, photo: number) {
  return `/api/v1/printers/${printer}/jobs/${job}/photos/${photo}`;
}
