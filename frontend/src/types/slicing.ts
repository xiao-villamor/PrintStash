import type { PrinterExpenses } from "./production-costing";

export interface SlicingEngine {
  id: string;
  name: string;
  version: string;
  binary_sha256: string;
}

export interface SliceSettings {
  layer_height: 0.12 | 0.16 | 0.2 | 0.24 | 0.28;
  seam_position: "aligned" | "nearest" | "random" | "back";
  wall_generator: "classic" | "arachne";
  enable_arc_fitting: boolean;
  wall_loops: number;
  top_shell_layers: number;
  bottom_shell_layers: number;
  sparse_infill_density: number;
  sparse_infill_pattern: "crosshatch" | "grid" | "gyroid" | "rectilinear" | "honeycomb";
  initial_layer_speed: number;
  outer_wall_speed: number;
  inner_wall_speed: number;
  sparse_infill_speed: number;
  enable_support: boolean;
  support_type: "tree(auto)" | "normal(auto)";
  support_threshold_angle: number;
  brim_type: "auto_brim" | "no_brim" | "outer_only" | "inner_only";
  brim_width: number;
  skirt_loops: number;
}

export interface BuildVolume {
  width: number;
  depth: number;
  height: number;
}

export interface BedExclusion {
  left: number;
  front: number;
  right: number;
  back: number;
}

export interface SliceProfile {
  id: string;
  sha256: string;
  machine: string;
  machine_model: string;
  filament_diameter_mm: number;
  nozzle_mm: number;
  initial_layer_height_mm: number;
  layer_heights_mm: SliceSettings["layer_height"][];
  filament: string;
  material: string;
  process: string;
  bed: BuildVolume & { origin_x?: number; origin_y?: number; exclusions?: BedExclusion[] };
  skirt_distance_mm?: number | null;
  defaults: SliceSettings;
}

export interface SliceFeed {
  id: string;
  label: string;
  material: string;
  spool_id: number | null;
  spool_name: string | null;
  observed_at: string | null;
  stale: boolean;
}

export interface SlicePrinter {
  id: number;
  name: string;
  model: string;
  profile_ids: string[];
  feeds: SliceFeed[];
}

export interface SliceFilament {
  id: number;
  name: string;
  material: string;
  cost_per_kg: number | null;
}

export interface SliceCatalog {
  profiles: SliceProfile[];
  printers: SlicePrinter[];
  filaments: SliceFilament[];
}

export interface StagedSource {
  token: string;
  filename: string;
  size_bytes: number;
  sha256: string;
}

export interface Pose {
  x: number;
  y: number;
  rx: number;
  ry: number;
  rz: number;
  scale: number;
}

export interface SliceObject extends Pose {
  source: number;
}

export interface SliceTarget {
  printer_id: number | null;
  feed_id: string | null;
  filament_profile_id: number | null;
}

export interface PlateLayout {
  number: number;
  objects: SliceObject[];
  settings: SliceSettings;
}

export interface SliceConfiguration extends SliceTarget {
  plate_number: number;
  other_plates: PlateLayout[];
  spool_id: number | null;
  engine_id: string;
  profile_id: string;
  profile_sha256: string;
  settings: SliceSettings;
  objects: SliceObject[];
}

export interface SliceInput {
  model_id: number;
  design_version_id: number;
  source_file_id: number;
  source_sha256: string;
  configuration: SliceConfiguration;
  extras: StagedSource[];
}

export interface SlicePlan extends SliceInput {
  engine: SlicingEngine;
  profile: SliceProfile;
  currency: string;
  target: {
    printer_name: string | null;
    printer_profile_id: number | null;
    expenses: PrinterExpenses | null;
    feed: SliceFeed | null;
    filament: SliceFilament | null;
  } | null;
  warnings: string[];
}

export interface SliceValidation {
  plan: SlicePlan;
  validation_token: string;
}

export interface SliceRequest {
  input: SliceInput;
  validation_token: string;
  idempotency_key: string;
}

export type SliceStage =
  | "queued"
  | "preparing"
  | "slicing"
  | "checking"
  | "completed"
  | "failed"
  | "cancelled"
  | "expired"
  | "saved";

export interface SliceResult {
  sha256: string;
  seconds: number;
  grams: number;
  layers: number;
  filament_cost: number;
  cost: {
    currency: string;
    material: number | null;
    machine: number | null;
    failure_allowance: number | null;
    electricity: number | null;
    total: number | null;
    energy_kwh: number | null;
  };
  warnings: string[];
}

export interface SliceSummary {
  id: string;
  model_id: number;
  design_version_id: number;
  source_file_id: number;
  stage: SliceStage;
  created_at: string;
  revision_file_id: number | null;
  error: string | null;
  result: SliceResult | null;
}

export interface SliceHistoryEntry extends SliceSummary {
  plate_number: number;
  plate_count: number;
  material: string;
  settings: SliceSettings;
}

export interface SliceHistoryPage {
  items: SliceHistoryEntry[];
  next_cursor: string | null;
}

export interface SliceStatus extends SliceSummary {
  plan: SlicePlan;
  job_id: string | null;
}

export interface SliceComparison {
  left: SliceStatus;
  right: SliceStatus;
  changed_settings: string[];
  source_changed: boolean;
  profile_changed: boolean;
  placement_changed: boolean;
  seconds_delta: number;
  grams_delta: number;
  cost_delta: number | null;
}
