import type { EditingBase } from "./editing";

/** Why Spoolman could not be used: a closed set from the server. */
export type SpoolmanFailure =
  | "disabled"
  | "not_configured"
  | "timeout"
  | "unreachable"
  | "transport"
  | "http";

export interface SpoolmanStatus extends EditingBase {
  enabled: boolean;
  base_url: string | null;
  has_api_key: boolean;
  write_enabled: boolean;
  /** Write back even when Spoolman reports an active spool (native-hook override). */
  write_force: boolean;
  connected: boolean;
  version: string | null;
  error: SpoolmanFailure | null;
  /** Spoolman's HTTP status when `error` is "http". */
  http_status: number | null;
  /** Moonraker's native Spoolman hook is already decrementing the active spool. */
  native_hook_detected: boolean;
}

export interface SpoolmanUpdate {
  enabled?: boolean;
  base_url?: string | null;
  api_key?: string | null;
  write_enabled?: boolean;
  write_force?: boolean;
}

export interface SpoolmanTestResult {
  connected: boolean;
  version: string | null;
  error: SpoolmanFailure | null;
  /** Spoolman's HTTP status when `error` is "http". */
  http_status: number | null;
  native_hook_detected: boolean;
}

export interface SpoolRead {
  id: number;
  filament_id: number | null;
  name: string | null;
  filament_name: string | null;
  vendor_name: string | null;
  material: string | null;
  color_hex: string | null;
  is_multicolor?: boolean;
  cost_per_kg: number | null;
  remaining_weight: number | null;
  used_weight: number | null;
  archived: boolean;
  location: string | null;
}
