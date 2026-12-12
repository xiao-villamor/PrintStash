import { getJson, requestApi, sendJson } from "@/lib/api/request";
import type { PrinterRead } from "@/types";

export interface LabPrinter {
  id: string;
  name: string;
  provider: "moonraker" | "bambu_lan";
  upload: boolean;
  start: boolean;
  generation: string;
  printer_id: number | null;
}

export interface RemoteLab {
  id: string;
  state: "unpaired" | "pending" | "offline" | "online" | "revoked";
  fingerprint: string | null;
  printers: LabPrinter[];
}

export function listRemoteLabs(signal: AbortSignal) {
  return getJson<{ enabled: boolean; sites: RemoteLab[] }>("/api/v1/connect/sites", { signal });
}

function labPath(site: string) {
  return `/api/v1/connect/sites/${encodeURIComponent(site)}`;
}

export function inviteLab(site: string) {
  return requestApi<{ invitation: string }>(`${labPath(site)}/invite`, { method: "POST" });
}

export function changeLabTrust(site: string, action: "approve" | "revoke", fingerprint: string) {
  return sendJson<void>(`${labPath(site)}/${action}`, "POST", { fingerprint });
}

export function bindLabPrinter(site: string, fingerprint: string, printer: LabPrinter) {
  return sendJson<PrinterRead>(`${labPath(site)}/bind`, "POST", {
    fingerprint,
    printer: printer.id,
    generation: printer.generation,
  });
}
