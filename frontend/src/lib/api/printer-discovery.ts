import type { PrinterCreate, PrinterProvider } from "@/types";
import type { PrinterVariant } from "@/types/printers";
import { getJson, sendJson, type GetJsonOptions } from "./request";

export type NetworkMode = "local" | "bridge" | "off";
export type DiscoveryCadence = "hourly" | "six_hours" | "daily";
export type ProbeMode = "off" | "on_demand" | "background";
export type DiscoveryMethod = "bambu_announcements" | "mdns" | "elegoo_broadcast" | "network_probe";
export type DetectorReason = "bridge_network" | "no_range" | "socket_unavailable";

export interface DiscoveredPrinter {
  id: number;
  provider: PrinterProvider;
  variant: PrinterVariant | null;
  method: DiscoveryMethod;
  host: string;
  address: string;
  name: string | null;
  model: string | null;
  serial: string | null;
  first_seen_at: string;
  last_seen_at: string;
  dismissed: boolean;
}

export type DiscoveryDetector = { method: DiscoveryMethod; finished_at: string } & (
  | { outcome: "ran"; reason: null }
  | { outcome: "unavailable" | "failed"; reason: DetectorReason }
);

export interface DiscoverySettings {
  background_enabled: boolean;
  cadence: DiscoveryCadence;
  probe_mode: ProbeMode;
  ranges: string[];
}

export interface PrinterDiscovery {
  network_mode: NetworkMode;
  own_range: string | null;
  suggested_range: string | null;
  settings: DiscoverySettings;
  detectors: DiscoveryDetector[];
  active_job_id: string | null;
  printers: DiscoveredPrinter[];
}

/** What to look through: announcements, the known ranges too, or one new range. */
export type DiscoveryScan = { listen_only: true } | { range?: string };

export type PrinterConnectionTest = { ok: true; code: null } | { ok: false; code: string };

const path = "/api/v1/printer-discovery";

export function readPrinterDiscovery(options?: GetJsonOptions) {
  return getJson<PrinterDiscovery>(path, options);
}

export function startPrinterDiscovery(scan: DiscoveryScan) {
  return sendJson<{ job_id: string }>(`${path}/scan`, "POST", scan);
}

export function saveDiscoverySettings(settings: DiscoverySettings) {
  return sendJson<DiscoverySettings>(`${path}/settings`, "PUT", settings);
}

export function dismissDiscoveredPrinter(id: number, dismissed: boolean) {
  return sendJson<DiscoveredPrinter>(`${path}/printers/${id}`, "PATCH", { dismissed });
}

export function testPrinterConnection(printer: PrinterCreate) {
  return sendJson<PrinterConnectionTest>("/api/v1/printers/connection-test", "POST", printer);
}
