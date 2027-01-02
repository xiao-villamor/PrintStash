import type { PlannedSpoolRead, PlannedSpoolWrite } from "@/types/print-spools";
import type { QueueJobCreate } from "@/types/printers";

/** The reservation API returns decimal strings, so presentation can retain precision. */
export type ReservationGrams = string;
export type ReservationState = "fits" | "shortage" | "needs_review" | "no_plan";
export type ReservationReason =
  | "insufficient_stock"
  | "inventory_unavailable"
  | "integration_disabled"
  | "selection_changed"
  | "plan_unverified"
  | "demand_unverified"
  | "spool_unavailable"
  | "material_changed"
  | "feed_changed"
  | "destination_unresolved"
  | "operator_review"
  | "requester_access_revoked"
  | "accounting_pending";

export interface ReservationObservation {
  state: "fresh" | "unavailable" | "disabled" | "not_required";
  observed_at: string | null;
  fresh_until: string | null;
}

export interface ReservationStock {
  spool_id: number;
  filament_id: number | null;
  name: string | null;
  material: string | null;
  color_hex: string | null;
  location: string | null;
  observed_g: ReservationGrams | null;
  pending_g: ReservationGrams;
  margin_g: ReservationGrams;
  free_g: ReservationGrams | null;
}

export interface ReservationLoading {
  printer_id: number | null;
  slot_key: string | null;
  tool_indexes: number[];
  tool_slots?: Record<number, string>;
}

export interface ReservationReplacement {
  spool_id: number;
  spool_filament_id: number;
  spool_selection_target: string;
  name: string | null;
  material: string;
  color_hex: string | null;
  location: string;
  free_g: ReservationGrams;
  loading: ReservationLoading;
}

export interface ReservationRoll {
  stock: ReservationStock;
  tool_indexes: number[];
  demand_g: ReservationGrams | null;
  shortage_g: ReservationGrams | null;
  loading?: ReservationLoading;
  replacements: ReservationReplacement[];
}

export interface ReservationAssessment {
  state: ReservationState;
  reason: ReservationReason | null;
  rolls: ReservationRoll[];
}

export interface ReservationPreviewInput extends Omit<QueueJobCreate, "start"> {
  mode: "send" | "queue";
  quantity?: number;
}

export interface ReservationPreview extends ReservationAssessment {
  file_id: number;
  plate_index: number | null;
  printer_id: number | null;
  quantity: number;
  first_short_copy: number | null;
  observation: ReservationObservation;
}

export interface ReservationMargin {
  margin_g: ReservationGrams;
  etag: string;
}

export interface ReservationQueueFilter {
  job_id?: number;
  printer_id?: number;
  limit?: number;
  offset?: number;
}

export interface ReservationQueueIdentity {
  job_id: number;
  printer_id: number | null;
  printer_name: string | null;
  file_id: number;
  plate_index: number | null;
}

export interface ReservationPlanRequirements {
  kind: "unknown" | "whole" | "per_tool";
  tool_indexes: number[];
  demand_ready: boolean;
  preserved: { tool_index: number | null; material: string; color_hex: string | null }[];
  required_materials?: { tool_index: number | null; material: string }[];
}

export type ReservationReleaseBlockerCode =
  | "feed_assignment_required"
  | "feed_assignment_incomplete"
  | "feed_slot_empty"
  | "feed_material_changed"
  | "feed_color_changed"
  | "feed_unit_missing"
  | "feed_state_unknown"
  | "feed_mapping_unsupported"
  | "material_mismatch_confirmation_required";

export interface ReservationReleaseBlocker {
  code: ReservationReleaseBlockerCode;
  slot_key: string | null;
}

export interface ReservationQueueRow extends ReservationQueueIdentity, ReservationAssessment {
  held: boolean;
  actions: ("reselect" | "release")[];
  planned: PlannedSpoolRead[];
  plan_requirements: ReservationPlanRequirements | null;
  selection_target: string | null;
  release_blocker?: ReservationReleaseBlocker | null;
  etag: string;
}

export interface ReservationAccountingItem {
  local_rolls?: Record<number, { name: string; remaining_g: number; revision: number }>;
  attempt_id: number;
  job_id: number | null;
  printer_id: number | null;
  printer_name: string | null;
  file_id: number | null;
  plate_index: number | null;
  spool_ids: number[];
  receipt_id: number | null;
  can_account: boolean;
  etag: string;
}

export interface ReservationQueueReview {
  observation: ReservationObservation;
  margin: ReservationMargin;
  total_jobs: number;
  held_jobs: number;
  first_shortage: (ReservationQueueIdentity & { rolls: ReservationRoll[] }) | null;
  jobs: ReservationQueueRow[];
  spools: ReservationStock[];
  accounting: ReservationAccountingItem[];
  next_offset: number | null;
}

export type ReservationQueueDecision =
  | { action: "release" }
  | {
      action: "reselect";
      spool_selection_target: string;
      spool_plan: PlannedSpoolWrite[];
    };

export interface ReservationJobReceipt {
  job_id: number;
  held: boolean;
  etag: string;
}

export type ReservationAccountingResolution =
  | "already_accounted"
  | "adjusted_externally"
  | "no_adjustment_needed";

export interface ReservationAccountingInput {
  spools: (
    | { spool_id: number; resolution: ReservationAccountingResolution }
    | { spool_id: number; resolution: "deduct"; grams: number; revision: number }
  )[];
}

export interface ReservationAccountingReceipt {
  attempt_id: number;
  etag: string;
}
