import { getJson, requestApi, sendJson } from "@/lib/api/request";

/** What can be wrong with a server the vault asks. */
export type DetectorProblem =
  | "address_not_allowed"
  | "unreachable"
  | "timeout"
  | "unauthorized"
  | "photo_unreachable"
  | "unexpected_answer";

/** What can be wrong with the model PrintStash runs itself. */
export type ModelProblem = "timeout" | "model_missing" | "model_failed" | "out_of_memory";

export interface DetectorServer {
  kind: "server";
  url: string;
  photo_base_url: string;
  has_access_token: boolean;
  problem: DetectorProblem | null;
  checked_at: string | null;
}

export interface DetectorModel {
  kind: "model";
  problem: ModelProblem | null;
  checked_at: string | null;
}

export type FailureDetector = DetectorServer | DetectorModel;

export type FailureModelInstallation =
  | { state: "installing"; job_id: string; progress: number }
  | {
      state: "failed";
      problem: "no_space" | "download_failed" | "wrong_file" | "does_not_run" | "interrupted";
    };

export interface FailureModel {
  size_bytes: number;
  source_url: string;
  installation: FailureModelInstallation | null;
}

export interface FailureDetectorState {
  detector: FailureDetector | null;
  model: FailureModel | null;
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

/** Download the model and use it. The answer already carries the running installation. */
export function installFailureModel() {
  return requestApi<FailureDetectorState>(`${DETECTOR}/model`, { method: "POST" });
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

export interface PrintPhoto {
  id: number;
  alert: {
    raised_at: string;
    state: "open" | "dismissed" | "ended";
    closed_at: string | null;
  } | null;
}

export function listPrintPhotos(printer: number, job: number, signal?: AbortSignal) {
  return getJson<PrintPhoto[]>(`/api/v1/printers/${printer}/jobs/${job}/photos`, { signal });
}

export function failureAlertPhotoPath(printer: number, job: number, photo: number) {
  return `/api/v1/printers/${printer}/jobs/${job}/photos/${photo}`;
}
