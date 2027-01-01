import type { EditingBase } from "./editing";

/** Why Spoolman could not be used: a closed set from the server. */
export type SpoolmanFailure =
  | "disabled"
  | "not_configured"
  | "timeout"
  | "unreachable"
  | "transport"
  | "malformed_inventory"
  | "http";

export interface SpoolmanStatus extends EditingBase {
  local_inventory?: boolean;
  enabled: boolean;
  base_url: string | null;
  has_api_key: boolean;
  write_enabled: boolean;
  /** Deprecated compatibility field. The server always returns false. */
  write_force: boolean;
  connected: boolean;
  version: string | null;
  error: SpoolmanFailure | null;
  /** Spoolman's HTTP status when `error` is "http". */
  http_status: number | null;
  /** Deprecated compatibility field. Check ownership for the individual printer. */
  native_hook_detected: boolean;
}

export interface SpoolmanUpdate {
  enabled?: boolean;
  base_url?: string | null;
  api_key?: string | null;
  write_enabled?: boolean;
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
  selection_target?: string | null;
  filament_id: number | null;
  name: string | null;
  filament_name: string | null;
  vendor_name: string | null;
  material: string | null;
  color_hex: string | null;
  cost_per_kg: number | null;
  remaining_weight: number | null;
  used_weight: number | null;
  archived: boolean;
  location: string | null;
}

type SpoolmanOwnershipReason =
  | "integration_disabled"
  | "write_disabled"
  | "component_absent"
  | "slicer_estimate"
  | "native_active"
  | "native_pending"
  | "not_configured"
  | "provider_unsupported"
  | "provider_unavailable"
  | "provider_permission_denied"
  | "provider_timeout"
  | "evidence_incomplete"
  | "controller_identity_unavailable"
  | "native_inactive"
  | "native_offline"
  | "configuration_changed";

export interface SpoolmanOwnership {
  printer_id: number;
  owner: "native" | "printstash" | "unknown" | "disabled";
  reason: SpoolmanOwnershipReason;
  observed_at: string;
  fresh_until: string;
  active_spool_id: number | null;
}

export type SpoolmanConsumptionReason =
  | Exclude<SpoolmanOwnershipReason, "component_absent" | "slicer_estimate">
  | "native_target_unverified"
  | "spool_mismatch"
  | "attempt_unverified"
  | "attempt_identity_collision"
  | "spool_not_chosen"
  | "interrupted_before_dispatch"
  | "dispatch_outcome_unknown"
  | "spool_selection_unverified"
  | "spool_selection_target_changed"
  | "applied";

export type SpoolmanConsumptionResolution =
  | "already_accounted"
  | "adjusted_externally"
  | "no_adjustment_needed";

export type SpoolmanConsumptionFilter = "needs_review" | "all";

export interface SpoolmanConsumptionReceipt extends EditingBase {
  id: number;
  print_job_id: number;
  printer_id: number;
  printer_name: string;
  spool_id: number | null;
  feed_key: string | null;
  grams: number;
  basis: "measured" | "estimated";
  state: "applied" | "needs_review" | "reconciled";
  reason: SpoolmanConsumptionReason;
  effect: "none" | "possible" | "confirmed" | "native_tracking";
  finished_at: string;
  observed_at: string | null;
  target_matches_current: boolean;
  can_reconcile: boolean;
  resolution: SpoolmanConsumptionResolution | null;
  resolved_at: string | null;
}

export interface SpoolmanConsumptionPage {
  items: SpoolmanConsumptionReceipt[];
  next_cursor: string | null;
}
