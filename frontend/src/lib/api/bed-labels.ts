import { getJson, requestApi, requestVisitorApi, sendJson } from "@/lib/api/request";
import type { PrinterStatus, PrintVerdict } from "@/types";

/** Who may use a label: whoever has it, or only accounts that may print there. */
export type BedLabelAccess = "label" | "account";

/** The label of a printer that works now. `path` is what its QR code opens. */
export interface BedLabel extends BedLabelPolicy {
  path: string;
  created_at: string;
}

export interface BedLabelPolicy {
  access: BedLabelAccess;
  photo_access: "hidden" | "camera" | "label";
}

export interface BedPrint {
  id: number;
  name: string;
  ended: "completed" | "failed" | "cancelled" | "unknown";
  finished_at: string | null;
  has_image: boolean;
  has_finish_photo: boolean;
  can_judge: boolean;
}

export interface BedNextPrint {
  id: number;
  name: string;
  has_image: boolean;
  start_at: string | null;
  hold_reason: string | null;
  blocked_reason: string | null;
}

/** One printer, as whoever scanned its label may see it. */
export interface Bed {
  printer_name: string;
  status: PrinterStatus;
  waits_for_release: boolean;
  has_current_print: boolean;
  current_name: string | null;
  remaining_minutes: number | null;
  paused_queue: boolean;
  maintenance: boolean;
  prints: BedPrint[];
  next_print: BedNextPrint | null;
}

export interface ClearedPrint {
  id: number;
  verdict: PrintVerdict | null;
}

const labelPath = (printer: number) => `/api/v1/printers/${printer}/bed-label`;
const bedPath = (token: string) => `/api/v1/bed-labels/${encodeURIComponent(token)}`;

export function getBedLabel(printer: number, signal?: AbortSignal) {
  return getJson<BedLabel | null>(labelPath(printer), { signal });
}

export function createBedLabel(printer: number, policy: BedLabelPolicy) {
  return sendJson<BedLabel>(labelPath(printer), "POST", policy);
}

export function changeBedLabel(printer: number, policy: BedLabelPolicy) {
  return sendJson<BedLabel>(labelPath(printer), "PATCH", policy);
}

export function removeBedLabel(printer: number) {
  return requestApi<void>(labelPath(printer), { method: "DELETE" });
}

export function getBed(token: string, signal?: AbortSignal) {
  return requestVisitorApi<Bed>(bedPath(token), { signal, cache: "no-store" });
}

export function clearBed(token: string, prints: readonly ClearedPrint[]) {
  return requestVisitorApi<{ confirmed: boolean }>(`${bedPath(token)}/clear`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prints }),
  });
}

export function bedPrintImage(token: string, print: number): string {
  return `${bedPath(token)}/prints/${print}/image`;
}

export function bedFinishPhoto(token: string, print: number): string {
  return `${bedPath(token)}/prints/${print}/finish-photo`;
}
