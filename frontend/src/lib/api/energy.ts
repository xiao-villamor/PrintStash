import { ApiError } from "@/lib/errors";
import { getJson, requestApi, sendJson } from "./request";

export type EnergyProvider = "home_assistant" | "shelly" | "tasmota";
export type EnergyHealth =
  | "draft"
  | "checking"
  | "connected"
  | "delayed"
  | "no_data"
  | "unauthorized"
  | "review"
  | "paused"
  | "retired";
export type Quantity = "energy" | "power";

interface HealthRead {
  health: EnergyHealth;
  last_success: string | null;
  error_code: string | null;
}

export interface ConnectionRead extends HealthRead {
  id: number;
  name: string;
  provider: EnergyProvider;
  version: number;
  allow_http: boolean;
}

interface ConnectionPage {
  items: ConnectionRead[];
  next_cursor: number | null;
}

interface Credentials {
  username?: string;
  token: string | null;
  allow_http: boolean;
}
interface ConnectionCreate extends Credentials {
  name: string;
  provider: EnergyProvider;
  endpoint: string;
}
type ConnectionPatch = { username?: string; version: number; name?: string } & (
  | { endpoint: string; token: string | null; allow_http: boolean }
  | { endpoint?: never; token?: string | null; allow_http?: never }
);
export type ConnectionAction = "pause" | "resume" | "retire";

export interface ProbeRequest {
  version: number;
  physical_id?: string;
  energy_entity?: string;
  power_entity?: string;
  output?: number;
  topic?: string;
  confirmed_total?: boolean;
  derived?: boolean;
  cadence_s?: 5 | 15 | 30 | 60;
  publication_s?: number;
  max_power_w?: number;
}

export interface ProbeAccepted {
  job_id: string;
  probe_id: string;
  expires_at: string;
}

export interface SensorRead {
  entity_id: string;
  name: string | null;
  quantity: Quantity;
  unit: string;
  value: number;
  observed_at: string;
  verified_time: boolean;
}

export interface ProbeRead {
  probe_id: string;
  expires_at: string;
  health: EnergyHealth;
  error_code: string | null;
  sensors: SensorRead[];
  bindable: boolean;
}

export interface BindingRead extends HealthRead {
  id: number;
  connection_id: number;
  physical_id: string;
  energy_entity: string | null;
  power_entity: string | null;
  cadence_s: number;
  publication_s: number;
  max_power_w: number;
  derived: boolean;
  started_at: string;
}

interface BindingWrite {
  probe_id: string;
  previous_id: number | null;
  immediate: boolean;
}

export interface MeterPoint {
  binding_id: number;
  quantity: Quantity;
  observed_at: string;
  value: number;
  verified_time: boolean;
  epoch: number;
}

export interface MeterRead extends Omit<HealthRead, "health"> {
  health: EnergyHealth | null;
  next_due: string | null;
  points: MeterPoint[];
  truncated: boolean;
}

const connections = "/api/v1/energy/connections";

function bindingPath(printer: number): string {
  return `/api/v1/printers/${printer}/energy-binding`;
}

// FastAPI validation bodies and unexpected proxies can echo the submitted target
// or token. Preserve the status and only known codes that affect the operator’s next step.
const safeErrorCodes = new Set([
  "energy_print_in_progress",
  "energy_outlet_in_use",
  "energy_probe_expired",
  "energy_probe_required",
]);

async function withRedactedErrors<T>(operation: Promise<T>): Promise<T> {
  try {
    return await operation;
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    if (!(error instanceof ApiError)) throw new ApiError(0, "energy_request_failed", "");
    const code = safeErrorCodes.has(error.code) ? error.code : String(error.status);
    throw new ApiError(error.status, code, "");
  }
}

export function listEnergyConnections(cursor: number | null, signal?: AbortSignal) {
  const page = cursor === null ? "" : `cursor=${cursor}&`;
  return withRedactedErrors(getJson<ConnectionPage>(`${connections}?${page}limit=50`, { signal }));
}

export function createEnergyConnection(body: ConnectionCreate) {
  return withRedactedErrors(sendJson<ConnectionRead>(connections, "POST", body));
}

export function updateEnergyConnection(id: number, body: ConnectionPatch) {
  return withRedactedErrors(sendJson<ConnectionRead>(`${connections}/${id}`, "PATCH", body));
}

export function transitionEnergyConnection(id: number, action: ConnectionAction, version: number) {
  return withRedactedErrors(
    sendJson<ConnectionRead>(`${connections}/${id}/${action}`, "POST", { version }),
  );
}

export function requestEnergyProbe(id: number, body: ProbeRequest) {
  return withRedactedErrors(sendJson<ProbeAccepted>(`${connections}/${id}/probe`, "POST", body));
}

export function readEnergyProbe(id: number, probe: string, signal?: AbortSignal) {
  return withRedactedErrors(
    getJson<ProbeRead>(`${connections}/${id}/sensors?probe_id=${encodeURIComponent(probe)}`, {
      signal,
    }),
  );
}

export function readEnergyBinding(printer: number, signal?: AbortSignal) {
  return withRedactedErrors(getJson<BindingRead | null>(bindingPath(printer), { signal }));
}

export function writeEnergyBinding(printer: number, body: BindingWrite) {
  return withRedactedErrors(sendJson<BindingRead>(bindingPath(printer), "PUT", body));
}

export function deleteEnergyBinding(printer: number, previousId: number) {
  return withRedactedErrors(
    requestApi<void>(`${bindingPath(printer)}?previous_id=${previousId}`, { method: "DELETE" }),
  );
}

export function readPrinterMeter(
  printer: number,
  hours: number,
  limit: number,
  signal?: AbortSignal,
) {
  return withRedactedErrors(
    getJson<MeterRead>(`/api/v1/printers/${printer}/energy?limit=${limit}&hours=${hours}`, {
      signal,
    }),
  );
}
