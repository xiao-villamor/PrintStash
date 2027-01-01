import type {
  SharedPrintArtifactFormat,
  SharedPrinterControl,
  SharedPrinterProviderId,
  SharedPrinterSetupOption,
} from "@/generated/printer-contracts";
import type { PrintJobFields } from "@/generated/print-job-fields";
import type { EditingBase } from "./editing";
import type { PrintOutcomeFields } from "./print-outcomes";
import type { JobProductionCost } from "./production-costing";
import type { PlannedSpoolWrite } from "./print-spools";

/**
 * One value inside a JSON blob a printer provider owns rather than PrintStash:
 * a Moonraker/Klipper config dump or a live status snapshot. These are relayed
 * verbatim and only ever read generically (rendered as text, JSON-stringified,
 * deep-merged), so the contract is "JSON", not `any`. `undefined` is a member
 * because provider payloads omit keys freely.
 */
export type ProviderJsonValue =
  | string
  | number
  | boolean
  | null
  | undefined
  | readonly ProviderJsonValue[]
  | { readonly [key: string]: ProviderJsonValue };

/** A provider-owned JSON object relayed verbatim (see `ProviderJsonValue`). */
export type ProviderJsonObject = Record<string, ProviderJsonValue>;

export type PrinterStatus = "unknown" | "offline" | "ready" | "printing" | "paused" | "error";

export type PrinterProvider = SharedPrinterProviderId;
export type PrinterVariant = "generic" | NonNullable<SharedPrinterSetupOption["variant"]>;
export type PrusaLinkAuthMode = "digest" | "api_key";

export type PrintJobState = PrintJobFields["state"];
export type ReproducibilityLevel = "exact" | "metadata" | "basic";
export type RoutingStrategy = PrintJobFields["routing_strategy"];
export type JobPriority = "low" | "normal" | "rush";
export type CompatibilityPolicy = "safe" | "allow_mismatch";
export type CompatibilityVerdict = "compatible" | "mismatch" | "unknown";
export type PrinterRole = "view" | "print" | "control" | "admin";
export type CameraRole = "view" | "manage";

export interface PrinterAccess {
  role: PrinterRole;
  can_view: boolean;
  can_print: boolean;
  can_control: boolean;
  can_admin: boolean;
}

export interface PrinterPermissionRead {
  id: number;
  user_id: number;
  username: string;
  printer_id: number;
  role: PrinterRole;
  created_at: string;
  updated_at: string;
}

export interface PrinterRead extends EditingBase {
  id: number;
  name: string;
  provider: PrinterProvider;
  moonraker_url: string;
  has_api_key: boolean;
  provider_variant?: PrinterVariant | null;
  bambu_host?: string | null;
  bambu_serial?: string | null;
  has_bambu_access_code: boolean;
  prusalink_url?: string | null;
  prusalink_auth_mode?: PrusaLinkAuthMode | null;
  prusalink_username?: string | null;
  has_prusalink_password: boolean;
  has_prusalink_api_key: boolean;
  elegoo_centauri_host?: string | null;
  elegoo_centauri_mainboard_id?: string | null;
  has_elegoo_centauri_access_code: boolean;
  octoprint_url?: string | null;
  has_octoprint_api_key: boolean;
  creality_url?: string | null;
  duet_url?: string | null;
  has_duet_password: boolean;
  ultimaker_url?: string | null;
  raise3d_url?: string | null;
  has_raise3d_password: boolean;
  flashforge_url?: string | null;
  flashforge_serial?: string | null;
  has_flashforge_check_code: boolean;
  model_name?: string | null;
  detected_model?: string | null;
  capabilities: PrinterCapabilities;
  start_options?: StartOption[];
  start_block?: "bambu_several_nozzles_unsupported" | "bambu_model_unknown" | null;
  access: PrinterAccess;
  notes: string | null;
  group: string | null;
  is_default: boolean;
  drain_mode: boolean;
  drain_reason: string | null;
  drain_updated_at: string | null;
  provider_material_sync_enabled: boolean;
  operator_release_required: boolean;
  cost_profile_id?: number | null;
  status: PrinterStatus;
  last_seen_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface PrinterCapabilities {
  can_start: boolean;
  can_pause: boolean;
  can_resume: boolean;
  can_cancel: boolean;
  can_live_status: boolean;
  can_upload: boolean;
  can_list_files: boolean;
  can_send_gcode: boolean;
  can_measure_consumption: boolean;
  can_report_material_state?: boolean;
  can_import_history: boolean;
  controls: readonly PrinterControl[];
  support_notes: string[];
  unsupported_actions: string[];
  accepted_print_formats: PrintArtifactFormat[];
}

export type PrintArtifactFormat = SharedPrintArtifactFormat;

/** What a person can change on a machine besides its prints and its motion. */
export type PrinterControl = SharedPrinterControl;

export interface PrinterDiagnosticCheck {
  name: string;
  ok: boolean;
  code?: string;
  detail?: string;
}

export interface PrinterDiagnostics {
  printer_id: number;
  provider: PrinterProvider;
  capabilities: {
    can_upload: boolean;
    can_start: boolean;
    can_pause: boolean;
    can_resume: boolean;
    can_cancel: boolean;
    can_live_status: boolean;
    can_list_files: boolean;
    can_send_gcode: boolean;
    can_measure_consumption: boolean;
    can_import_history: boolean;
  };
  unsupported_actions: string[];
  notes: string[];
  checks: PrinterDiagnosticCheck[];
  ok: boolean;
}

/** Something a printer said, without what identifies it. `withheld` counts what was left out. */
export interface PrinterMessage {
  at: string;
  kind: "message" | "status" | "problem";
  content: ProviderJsonObject | null;
  withheld: number;
  problem: string | null;
}

/** `heard_here` is false when another process listens to the printer. */
export interface PrinterMessages {
  heard_here: boolean;
  messages: PrinterMessage[];
}

/** A report written to be sent to someone else. Shown and copied as the server wrote it. */
export type PrinterDiagnosticReport = ProviderJsonObject & { format: string };

export interface MoonrakerConfigRead {
  printer_id: number;
  server_info: ProviderJsonObject;
  printer_info: ProviderJsonObject;
  moonraker_config: ProviderJsonObject;
  klipper_config: ProviderJsonObject;
}

export interface PrinterFileRead {
  delete_etag: string;
  plate_index?: number | null;
  id: number;
  printer_id: number;
  printer_name: string | null;
  file_id: number | null;
  model_id: number | null;
  model_name: string | null;
  original_filename: string | null;
  remote_filename: string;
  size_bytes: number | null;
  sha256: string | null;
  matched_by: string;
  modified_at: string | null;
  last_seen_at: string;
  missing_since: string | null;
  created_at: string;
  updated_at: string;
}

export interface PrinterCreate {
  name: string;
  provider?: PrinterProvider;
  moonraker_url?: string;
  api_key?: string;
  provider_variant?: PrinterVariant;
  bambu_host?: string;
  bambu_serial?: string;
  bambu_access_code?: string;
  prusalink_url?: string;
  prusalink_auth_mode?: PrusaLinkAuthMode;
  prusalink_username?: string;
  prusalink_password?: string;
  prusalink_api_key?: string;
  elegoo_centauri_host?: string;
  elegoo_centauri_access_code?: string;
  elegoo_centauri_mainboard_id?: string;
  octoprint_url?: string;
  octoprint_api_key?: string;
  octoprint_key_request?: string;
  creality_url?: string;
  duet_url?: string;
  duet_password?: string;
  ultimaker_url?: string;
  raise3d_url?: string;
  raise3d_password?: string;
  flashforge_url?: string;
  flashforge_serial?: string;
  flashforge_check_code?: string;
  model_name?: string;
  notes?: string;
  group?: string;
  provider_material_sync_enabled?: boolean;
  operator_release_required?: boolean;
  cost_profile_id?: number | null;
}

export interface PrinterUpdate {
  provider?: PrinterProvider;
  name?: string;
  moonraker_url?: string;
  api_key?: string;
  provider_variant?: PrinterVariant | null;
  bambu_host?: string;
  bambu_serial?: string;
  bambu_access_code?: string;
  prusalink_url?: string;
  prusalink_auth_mode?: PrusaLinkAuthMode;
  prusalink_username?: string;
  prusalink_password?: string;
  prusalink_api_key?: string;
  elegoo_centauri_host?: string;
  elegoo_centauri_access_code?: string;
  elegoo_centauri_mainboard_id?: string;
  octoprint_url?: string;
  octoprint_api_key?: string;
  creality_url?: string;
  duet_url?: string;
  duet_password?: string | null;
  ultimaker_url?: string;
  raise3d_url?: string;
  raise3d_password?: string;
  flashforge_url?: string;
  flashforge_serial?: string;
  flashforge_check_code?: string;
  model_name?: string;
  notes?: string;
  group?: string;
  provider_material_sync_enabled?: boolean;
  operator_release_required?: boolean;
  cost_profile_id?: number | null;
}

export interface FeedSelection {
  filament_index: number;
  slot_key: string;
  expected_material: string;
  expected_color: string;
  expected_tray_uuid?: string | null;
}

export interface FeedAssignment extends FeedSelection {
  spool_replaced: boolean;
  printer_estimated_usage_pct_points?: number | null;
}

/** Where a retried job failed before. */
export interface EarlierAttemptRead {
  printer_id: number | null;
  printer_name: string | null;
  error: string | null;
  failed_at: string;
}

/** A printer's own job list says how each print came out; a queue answer does not. */
export interface PrintJobRead extends PrintJobFields, Partial<PrintOutcomeFields> {
  is_print: boolean;
  feed_assignment?: FeedAssignment[];
  hold_reason?: string | null;
  start_mode?: "at_time" | "cheapest" | null;
  scheduled_start_at?: string | null;
  latest_start_at?: string | null;
  stock_held?: boolean;
  actual_duration_s?: number | null;
  production_cost?: JobProductionCost | null;
  artifact_capture_error_code?: string | null;
  artifact_capture_error_message?: string | null;
  reproducibility_level?: ReproducibilityLevel;
  toolpath_preview_url?: string | null;
  identity?: PrintJobIdentityRead;
  metadata?: PrintJobReportedMetadataRead;
  reproducibility?: PrintJobReproducibilityRead;
  download_url?: string | null;
  batch_id?: number | null;
  copy_index?: number | null;
  batch_quantity?: number | null;
  waits_for_maintenance_until?: string | null;
  earlier_attempts?: EarlierAttemptRead[];
  priority?: JobPriority;
  target_group?: string | null;
  compatibility_policy?: CompatibilityPolicy;
  material_override_by?: number | null;
  material_override_at?: string | null;
  operator_gate_state?: "not_required" | "pending" | "released" | "held";
  operator_decided_by?: number | null;
  operator_decided_at?: string | null;
}

export interface PrintJobIdentityRead {
  display_name: string | null;
  task_id: string | null;
  subtask_id: string | null;
  project_id: string | null;
  profile_id: string | null;
  gcode_file: string | null;
  plate_index: number | null;
}

export interface PrintJobReportedMetadataRead {
  current_layer: number | null;
  total_layers: number | null;
  nozzle_diameter: number | null;
}

export interface PrintJobReproducibilityErrorRead {
  code: string;
  message: string;
}

export interface PrintJobReproducibilityRead {
  level: ReproducibilityLevel;
  identity: PrintJobIdentityRead;
  metadata: PrintJobReportedMetadataRead;
  error?: PrintJobReproducibilityErrorRead | null;
  download_url?: string | null;
  toolpath_preview_url?: string | null;
}

export interface SendToPrinter {
  start_options?: StartOptions;
  feed_assignment?: FeedSelection[];
  file_id: number;
  plate_index?: number | null;
  start_print?: boolean;
  remote_filename?: string;
  spool_id?: number | null;
  spool_name?: string | null;
  spool_filament_id?: number | null;
  spool_selection_target?: string;
  compatibility_policy?: CompatibilityPolicy;
  compatibility_confirmation?: string;
}

export type StartOption =
  | "bed_levelling"
  | "flow_calibration"
  | "timelapse"
  | "first_layer_inspection";

/** What someone decided about a start. An absent option is the printer's decision. */
export type StartOptions = Partial<Record<StartOption, boolean>>;

export type PrinterLight = "chamber" | "chamber_2";

export type PrinterLightState = { light: PrinterLight; on: boolean };

export type SpeedProfile = "silent" | "standard" | "sport" | "ludicrous";

export type CardFolder = "root" | "models" | "timelapse";

export interface CardFileRead {
  name: string;
  size_bytes: number;
  delete_etag: string;
}

export interface StartPrinterFile {
  start_options?: StartOptions;
  feed_assignment?: FeedSelection[];
  remote_filename: string;
  file_id?: number | null;
}

export interface Dashboard {
  total_printers: number;
  status_counts: Record<string, number>;
  active_jobs: number;
  groups: DashboardGroup[];
}

export interface DashboardGroup {
  name: string;
  count: number;
  status_counts: Record<string, number>;
}

export type PrinterAxis = "x" | "y" | "z";
export type PrinterTuning = "fan" | "speed" | "flow";

/** What the printer does inside a print. A `paused_` stage says why it stopped. */
export type PrintStage =
  | "heating"
  | "bed_leveling"
  | "bed_heating"
  | "bed_cooling"
  | "vibration_calibration"
  | "flow_calibration"
  | "sensor_calibration"
  | "temperature_check"
  | "bed_scanning"
  | "first_layer_inspection"
  | "homing"
  | "nozzle_cleaning"
  | "hotend_heating"
  | "hotend_cooling"
  | "chamber_heating"
  | "chamber_cooling"
  | "filament_change"
  | "filament_loading"
  | "filament_unloading"
  | "final_filament_unloading"
  | "finishing"
  | "preparing"
  | "paused_by_user"
  | "paused_by_file"
  | "paused_by_app"
  | "paused_by_printer"
  | "paused_no_flow"
  | "paused_filament_runout"
  | "paused_cover_open"
  | "paused_nozzle_temperature"
  | "paused_bed_temperature"
  | "paused_chamber_temperature"
  | "paused_skipped_step"
  | "paused_ams_disconnected"
  | "paused_fan"
  | "paused_nozzle_covered"
  | "paused_cutter"
  | "paused_first_layer"
  | "paused_nozzle_clogged";

export type FaultSeverity = "fatal" | "serious" | "common" | "notice";
export type FaultPart = "motion" | "mainboard" | "ams" | "toolhead" | "camera";
export type FaultCause =
  | "bed_temperature_sensor"
  | "filament_not_fed"
  | "filament_runout"
  | "wrong_build_plate"
  | "bed_not_heating"
  | "nozzle_not_heating"
  | "nozzle_temperature_sensor"
  | "chamber_temperature_sensor"
  | "z_motor"
  | "leveling_sensor"
  | "leveling_failed"
  | "mainboard_fan"
  | "hotend_fan"
  | "part_fan"
  | "auxiliary_fan"
  | "chamber_fan"
  | "toolhead_cover_off"
  | "toolhead_disconnected"
  | "air_vent"
  | "filament_not_loaded"
  | "filament_station_jam"
  | "filament_not_extruding"
  | "filament_stuck"
  | "filament_cutter"
  | "cloud_unreachable"
  | "file_damaged"
  | "file_for_another_printer";

export type PrinterFault = {
  code: string;
  severity: FaultSeverity | null;
  part: FaultPart | null;
  cause: FaultCause | null;
};

export type MaintenanceTask =
  | "clean_carbon_rods"
  | "lubricate_lead_screws"
  | "lubricate_linear_rods"
  | "lubricate_rails"
  | "clean_hotend_changer"
  | "replace_hotend_latch"
  | "clean_air_filter"
  | "clean_laser"
  | "replace_air_filter";

/** Upkeep the printer asks for until a person confirms it there. It is not a fault. */
export type PrinterUpkeep = { code: string; task: MaintenanceTask };

export type NozzleSide = "left" | "right";

/** One nozzle of a printer with several. Null is a value the printer did not report. */
export type NozzleReading = {
  side?: NozzleSide | null;
  temperature?: number | null;
  target?: number | null;
};

export type AmsModel =
  | "ams"
  | "ams_lite"
  | "ams_lite_a2"
  | "ams_2_pro"
  | "ams_ht"
  | "ams_3h"
  | "ams_3p";

/** The condition of one AMS. `dryness` is the printer's own grade, 1 humid to 5 dry. */
export type MaterialUnitCondition = {
  unit: string;
  name: string;
  model: AmsModel | null;
  humidity_percent: number | null;
  dryness: number | null;
  temperature: number | null;
  drying_minutes: number | null;
};

/** Facts a printer reports about itself. An absent one is unknown. */
export type PrinterDeviceFacts = {
  firmware?: string;
  wifi_dbm?: number;
  developer_mode?: "on" | "off";
  lights?: readonly PrinterLightState[];
  speed_profile?: SpeedProfile;
};

/** One object of a print, under the name that the printer gives it. */
export interface PrintObject {
  name: string;
  center: readonly [number, number] | null;
  skipped: boolean;
  printing: boolean;
}

export interface PrintObjects {
  filename: string;
  started_at: string | null;
  objects: readonly PrintObject[];
}

export interface PrinterSnapshot {
  print_stats?: {
    state?: string;
    filename?: string;
    print_duration?: number;
    total_duration?: number;
    remaining_minutes?: number | null;
    external_display_name?: string | null;
    external_task_id?: string | null;
    external_subtask_id?: string | null;
    external_nozzle_diameter?: number | null;
    external_plate_index?: number | null;
    external_current_layer?: number | null;
    external_total_layers?: number | null;
    message?: string;
    stage?: PrintStage | null;
  };
  print_objects?: { count: number; skipped: number };
  faults?: { active: readonly PrinterFault[]; maintenance: readonly PrinterUpkeep[] };
  material_units?: { units: readonly MaterialUnitCondition[] };
  material_feed?: { slot_key: string | null };
  device?: PrinterDeviceFacts;
  virtual_sdcard?: {
    progress?: number | null;
    file_position?: number;
    file_size?: number | null;
  };
  extruder?: { temperature?: number | null; target?: number; can_extrude?: boolean };
  gcode_move?: {
    speed_factor?: number | null;
    extrude_factor?: number | null;
    absolute_coordinates?: boolean;
    absolute_extrude?: boolean;
  };
  bambu_storage?: { card_present?: boolean };
  "temperature_sensor chamber"?: { temperature?: number | null };
  "heater_generic chamber"?: { temperature?: number | null };
  heater_bed?: { temperature?: number | null; target?: number };
  fan?: { speed?: number | null };
  toolhead?: {
    position?: number[];
    homed_axes?: string;
    axis_minimum?: number[];
    axis_maximum?: number[];
    extruder?: string | null;
  };
  idle_timeout?: { state?: string };
  webhooks?: { state?: string; state_message?: string };
  // Providers send more sections than the ones named above (and differ between
  // Moonraker, Bambu and OctoPrint), so the snapshot stays open — but open to
  // JSON, not to `any`.
  [key: string]: ProviderJsonValue;
  [key: `temperature_sensor nozzle T${number}`]: NozzleReading | undefined;
}

export interface PrinterStatusResponse {
  printer: PrinterRead;
  snapshot: PrinterSnapshot;
}

export interface FleetPrinterTelemetry {
  nozzle_c: number | null;
  bed_c: number | null;
  part_fan_speed: number | null;
}

/** The smart outlet bound to a printer. `watts` is null without a report in the last ten minutes. */
export interface FleetPrinterPower {
  connection_name: string;
  health:
    | "draft"
    | "checking"
    | "connected"
    | "delayed"
    | "no_data"
    | "unauthorized"
    | "review"
    | "paused"
    | "retired";
  watts: number | null;
  observed_at: string | null;
}

export interface FleetSpoolLevel {
  printer_id: number;
  slot_key: string;
  spool_id: number;
  remaining_weight: number | null;
  used_weight: number | null;
}

/** Spoolman amounts for the spools loaded in the caller's printers. */
export interface FleetSpoolLevels {
  status: "available" | "not_configured" | "unavailable";
  read_at: string | null;
  levels: FleetSpoolLevel[];
}

export interface FleetSummary {
  total_printers: number;
  queued_jobs: number;
  active_jobs: number;
  draining_printers: number;
  maintenance_printers: number;
  attention_jobs: number;
  printers: Array<{
    printer_id: number;
    name: string;
    status: string;
    progress: number | null;
    remaining_minutes?: number | null;
    group: string | null;
    loaded_slots: string[];
    loaded_material_slots?: Pick<
      MaterialSlotRead,
      | "slot_key"
      | "label"
      | "material_type"
      | "material_brand"
      | "spool_filament_id"
      | "color_hex"
      | "spool_id"
      | "spool_name"
      | "remain_percent"
    >[];
    telemetry?: FleetPrinterTelemetry | null;
    power?: FleetPrinterPower | null;
    nozzle_diameter_mm: number | null;
    current_job_id: number | null;
    current_job_name: string | null;
    current_priority: JobPriority | null;
    next_job_id: number | null;
    next_job_name: string | null;
    next_priority: JobPriority | null;
    next_start_at?: string | null;
    drain_mode: boolean;
    maintenance: boolean;
    pending_operator_release: boolean;
    failure_suspected: boolean;
  }>;
}

/** When a queued print may start. Instants carry a UTC offset. */
export type StartRequest =
  | { mode: "asap" }
  | { mode: "at_time"; at: string }
  | { mode: "cheapest"; latest_start_at: string };

export type CheapestStart =
  | {
      status: "available";
      start_at: string;
      saving_percent: number | null;
      saving_amount: number | null;
      currency: string;
    }
  | {
      status: "unavailable";
      reason:
        | "cheapest_start_needs_printer"
        | "cheapest_start_no_tariff"
        | "cheapest_start_fixed_tariff"
        | "cheapest_start_no_estimate";
    };

export interface QueueJobCreate {
  start_options?: StartOptions;
  feed_assignment?: FeedSelection[];
  file_id: number;
  plate_index?: number | null;
  strategy: RoutingStrategy;
  printer_id?: number | null;
  spool_id?: number | null;
  spool_name?: string | null;
  spool_filament_id?: number | null;
  /** Per-tool plan; sent instead of the single `spool_*` fields. */
  spool_plan?: PlannedSpoolWrite[];
  spool_selection_target?: string;
  priority?: JobPriority;
  target_group?: string | null;
  compatibility_policy?: CompatibilityPolicy;
  compatibility_confirmation?: string;
  start?: StartRequest;
}

export interface QueueJobUpdate {
  feed_assignment?: FeedSelection[];
  strategy?: RoutingStrategy;
  printer_id?: number | null;
  queue_position?: number;
  expected_updated_at?: string;
  priority?: JobPriority;
  target_group?: string | null;
  compatibility_policy?: CompatibilityPolicy;
  compatibility_confirmation?: string;
  start?: StartRequest;
}

/** Who reported a slot or tool. Mirrors the backend enum. */
export type MaterialSource =
  | "manual"
  | "bambu_ams"
  | "moonraker_spoolman"
  | "qidi_box"
  | "creality_cfs"
  | "snapmaker_u1"
  | "happy_hare"
  | "moonraker_lanes"
  | "flashforge_station"
  | "elegoo_canvas";

/** What a slot's state rests on. Mirrors the backend enum. */
export type MaterialPresenceBasis = "sensor" | "tag" | "declared" | "unknown";

export interface MaterialToolRead {
  tool_key: string;
  label: string;
  nozzle_diameter_mm: number | null;
  source: MaterialSource;
  observed_at: string | null;
  stale: boolean;
}

export interface MaterialSlotRead {
  tray_uuid?: string | null;
  tray_info_idx?: string | null;
  remain_percent?: number | null;
  slot_key: string;
  label: string;
  tool_key: string | null;
  state: "loaded" | "empty" | "unknown";
  presence_basis: MaterialPresenceBasis;
  source: MaterialSource;
  confidence: "operator_set" | "provider_reported" | "externally_tracked";
  material_type: string | null;
  material_brand: string | null;
  color_hex: string | null;
  /** A Moonraker or FilaMan reference with unverified inventory identity. */
  external_spool_id?: number | null;
  spool_id: number | null;
  spool_name: string | null;
  spool_filament_id: number | null;
  observed_at: string | null;
  stale: boolean;
}

export interface PrinterMaterialStateRead {
  printer_id: number;
  updated_at: string;
  provider_sync_enabled: boolean;
  tools: MaterialToolRead[];
  slots: MaterialSlotRead[];
}

export interface ManualMaterialStateUpdate {
  mode?: "merge" | "replace";
  removed_slot_keys?: string[];
  expected_updated_at?: string;
  tools: Array<
    | { tool_key: string; label: string; nozzle_diameter_mm?: number | null }
    | { tool_key: "tool0"; label?: never; nozzle_diameter_mm: number | null }
  >;
  slots: Array<{
    slot_key: string;
    label: string;
    tool_key?: string | null;
    state: "loaded" | "empty" | "unknown";
    material_type?: string | null;
    material_brand?: string | null;
    color_hex?: string | null;
    spool_id?: number | null;
    spool_name?: string | null;
    spool_filament_id?: number | null;
    spool_selection_target?: string;
  }>;
}

export interface CompatibilityPrinterRead {
  printer_id: number;
  verdict: CompatibilityVerdict;
  reasons: string[];
  missing_materials: string[];
  color_advisories: string[];
  compatibility_confirmation?: string | null;
}

export interface CompatibilityRead {
  file_id: number;
  sliced_for?: string | null;
  requirements: Array<{
    tool_index: number;
    material_type: string | null;
    color_hex: string | null;
  }>;
  nozzle_diameter_mm: number | null;
  printers: CompatibilityPrinterRead[];
}

export interface BatchCreate extends QueueJobCreate {
  quantity: number;
}

export interface PrintBatchRead {
  id: number;
  file_id: number;
  model_id: number;
  quantity: number;
  routing_strategy: RoutingStrategy;
  priority: JobPriority;
  target_group: string | null;
  compatibility_policy: CompatibilityPolicy;
  requested_by: number | null;
  created_at: string;
  updated_at: string;
  jobs: PrintJobRead[];
}

export interface PrinterRoutingUpdate {
  is_default?: boolean;
  drain_mode?: boolean;
  drain_reason?: string | null;
}

export interface MaintenanceWindow {
  id: number;
  printer_id: number;
  starts_at: string;
  ends_at: string;
  reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface MaintenanceLog {
  id: number;
  printer_id: number;
  performed_at: string;
  category: string;
  note: string | null;
  counter_value: number | null;
  counter_unit: string | null;
  created_at: string;
  updated_at: string;
}

/** The kinds of care PrintStash counts print hours for. */
export type MaintenanceCare = "lubrication" | "belts" | "nozzle";

export interface CareInterval {
  care: MaintenanceCare;
  print_hours: number;
}

export interface PrinterCare {
  care: MaintenanceCare;
  last_done_at: string;
  print_hours_since: number;
}

export interface PrinterCares {
  printer_id: number;
  print_hours: number;
  cares: PrinterCare[];
}

export interface FleetCare {
  intervals: CareInterval[];
  printers: PrinterCares[];
  planned: MaintenanceWindow[];
}

export interface ServicePage {
  items: MaintenanceLog[];
  total: number;
}
