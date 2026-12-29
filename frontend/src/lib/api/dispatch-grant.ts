import { getJson, requestApi, sendJson } from "@/lib/api/request";

export type DispatchGrantState =
  | "off"
  | "granted"
  | "connection_changed"
  | "enabled_by_server"
  | "needs_server";

export const EVIDENCE_LEVELS = ["emulator_only", "user_report", "hardware_validated"] as const;
export type EvidenceLevel = (typeof EVIDENCE_LEVELS)[number];

export interface ActionEvidence {
  action: "live_status" | "upload" | "start" | "pause" | "resume" | "cancel";
  level: EvidenceLevel;
}

export interface DispatchGrant {
  state: DispatchGrantState;
  /** Null while the saved connection is incomplete. */
  address: string | null;
  machines: string[];
  evidence: ActionEvidence[];
}

const path = (printer: number) => `/api/v1/printers/${printer}/dispatch-grant`;

export function getDispatchGrant(printer: number, signal?: AbortSignal) {
  return getJson<DispatchGrant>(path(printer), { signal });
}

export function allowDispatch(printer: number, address: string) {
  return sendJson<DispatchGrant>(path(printer), "PUT", { address });
}

export function withdrawDispatch(printer: number) {
  return requestApi<DispatchGrant>(path(printer), { method: "DELETE" });
}
