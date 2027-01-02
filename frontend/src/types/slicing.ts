import type { PrinterExpenses } from "./production-costing";

export type SliceCapability =
  | "object_settings"
  | "support_paint"
  | "modifiers"
  | "multicolor"
  | "color_paint";

export interface UnavailableSliceEngine {
  id: string;
  execution: "desktop" | "server" | "container" | "browser";
  label: string;
}

export interface SlicingEngines {
  enabled: boolean;
  engines: SlicingEngine[];
  unavailable?: UnavailableSliceEngine[];
}

export interface SlicingEngine {
  execution?: UnavailableSliceEngine["execution"];
  label?: string;
  provider_sha256?: string;
  capabilities?: SliceCapability[];
  id: string;
  name: string;
  version: string;
  binary_sha256: string;
}

type SurfacePattern = "monotonicline" | "monotonic" | "rectilinear" | "concentric";

export interface ExpertSettings {
  initial_layer_print_height?: number;
  initial_layer_infill_speed?: number;
  initial_layer_acceleration?: number;
  close_fan_the_first_x_layers?: number;
  fan_min_speed?: number;
  fan_max_speed?: number;
  overhang_fan_speed?: number;
  top_shell_thickness?: number;
  bottom_shell_thickness?: number;
  top_surface_pattern?: SurfacePattern;
  bottom_surface_pattern?: SurfacePattern;
  top_surface_speed?: number;
  default_acceleration?: number;
  outer_wall_acceleration?: number;
  inner_wall_acceleration?: number;
  support_filament?: number;
  support_interface_filament?: number;
  support_on_build_plate_only?: boolean;
  support_top_z_distance?: number;
  support_bottom_z_distance?: number;
  support_object_xy_distance?: number;
  support_interface_top_layers?: number;
  support_interface_bottom_layers?: number;
  support_speed?: number;
  support_interface_speed?: number;
  ironing_type?: "no ironing" | "top" | "topmost" | "solid";
  ironing_flow?: number;
  ironing_spacing?: number;
  ironing_speed?: number;
}

export interface SliceSettings {
  expert?: ExpertSettings;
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
  expert_defaults?: ExpertSettings;
  initial_layer_height_range_mm?: [number, number];
  max_acceleration_mm_s2?: number;
  multicolor?: boolean;
  palette_compatibility_sha256?: string;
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

export type SlotMaterial =
  | { feed_id: string; spool_id: number | null }
  | { filament_profile_id: number };

export interface FilamentSlot {
  supply?: SlotMaterial;
  profile_id: string;
  profile_sha256: string;
  color: string;
}

export type SliceOverrides = Partial<
  Pick<
    SliceSettings,
    | "wall_loops"
    | "top_shell_layers"
    | "bottom_shell_layers"
    | "sparse_infill_density"
    | "sparse_infill_pattern"
    | "outer_wall_speed"
    | "inner_wall_speed"
  >
>;

export interface SupportRange {
  first: number;
  last: number;
  mode: "enforce" | "block";
}

export interface ColorRange {
  first: number;
  last: number;
  filament: number;
}

export interface SliceModifier {
  kind: "modifier" | "negative" | "support_enforcer" | "support_blocker";
  x: number;
  y: number;
  z: number;
  width: number;
  depth: number;
  height: number;
  overrides?: SliceOverrides;
}

export interface ObjectOptions {
  filament?: number;
  overrides?: SliceOverrides;
  supports?: SupportRange[];
  colors?: ColorRange[];
  modifiers?: SliceModifier[];
}

export interface Pose extends ObjectOptions {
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
  filaments?: FilamentSlot[];
  plate_number: number;
  other_plates: PlateLayout[];
  spool_id: number | null;
  engine_id: string;
  provider_sha256?: string;
  profile_id: string;
  profile_sha256: string;
  settings: SliceSettings;
  objects: SliceObject[];
}

export interface ProjectSource {
  format: "3mf" | "step";
  manifest_sha256: string;
  warnings?: string[];
  parts: string[];
  acknowledged: boolean;
}

export interface ImportedPart extends BuildVolume {
  name: string;
  sha256: string;
  size_bytes: number;
  triangles: number;
}

export interface ImportManifest {
  format: ProjectSource["format"];
  source_sha256: string;
  units: string;
  printer_model: string | null;
  nozzle_mm: number | null;
  process: string | null;
  filaments: { slot: number; material: string | null; color: string | null; name: string | null }[];
  parts: ImportedPart[];
  settings: Partial<SliceSettings>;
  plates: {
    number: number;
    name: string | null;
    objects: SliceObject[];
    settings: Partial<SliceSettings>;
  }[];
  warnings: string[];
  requires_confirmation: boolean;
}

export interface ProjectDescription {
  manifest: ImportManifest;
  project: ProjectSource;
}

export interface SliceInput {
  project?: ProjectSource;
  model_id: number;
  design_version_id: number;
  source_file_id: number;
  source_sha256: string;
  configuration: SliceConfiguration;
  extras: StagedSource[];
}

export interface SlicePlan extends SliceInput {
  client_output?: { sha256: string; warnings: string[] };
  additional_materials?: { feed: SliceFeed | null; filament: SliceFilament | null }[];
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
  filament_grams?: number[];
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

export interface ObjectChange {
  previous_number?: number;
  number: number;
  fields: (keyof SliceOverrides | Exclude<keyof ObjectOptions, "overrides">)[];
}

export interface SliceComparison {
  left: SliceStatus;
  right: SliceStatus;
  changed_settings: string[];
  changed_objects: ObjectChange[];
  artifact_changed: boolean;
  source_changed: boolean;
  profile_changed: boolean;
  placement_changed: boolean;
  placement_pairs: (
    | { previous_number: number; number: number | null }
    | { previous_number: null; number: number }
  )[];
  seconds_delta: number;
  grams_delta: number;
  filament_grams_delta?: number[] | null;
  cost_delta: number | null;
}
