import type {
  SliceCatalog,
  SliceProfile,
  SliceSettings,
  SliceStatus,
  SlicingEngine,
} from "@/types/slicing";
import { aModel, aRevision } from "./factories";

export const sliceFile = aRevision({
  id: 9,
  file_type: "stl",
  design_version_id: 52,
  original_filename: "Bracket.stl",
});
export const sliceModel = aModel({
  files: [sliceFile],
  active_design_version_id: sliceFile.design_version_id,
});
export const sliceEngine: SlicingEngine = {
  id: "orca",
  name: "OrcaSlicer",
  version: "2.5.3",
  binary_sha256: "d".repeat(64),
};
export const sliceDefaults: SliceSettings = {
  layer_height: 0.2,
  seam_position: "aligned",
  wall_generator: "classic",
  enable_arc_fitting: true,
  wall_loops: 2,
  top_shell_layers: 5,
  bottom_shell_layers: 3,
  sparse_infill_density: 15,
  sparse_infill_pattern: "crosshatch",
  initial_layer_speed: 50,
  outer_wall_speed: 200,
  inner_wall_speed: 300,
  sparse_infill_speed: 270,
  enable_support: false,
  support_type: "tree(auto)",
  support_threshold_angle: 30,
  brim_type: "auto_brim",
  brim_width: 5,
  skirt_loops: 0,
};
export const sliceProfile: SliceProfile = {
  id: "x1c-standard",
  sha256: "c".repeat(64),
  machine: "Bambu Lab X1 Carbon 0.4 nozzle",
  machine_model: "Bambu Lab X1 Carbon",
  nozzle_mm: 0.4,
  initial_layer_height_mm: 0.2,
  layer_heights_mm: [0.12, 0.16, 0.2, 0.24, 0.28],
  filament: "PLA Basic",
  material: "PLA",
  filament_diameter_mm: 1.75,
  process: "0.20 mm Standard",
  bed: { width: 256, depth: 256, height: 250 },
  defaults: sliceDefaults,
};

const spool = {
  id: "external:1",
  label: "External",
  material: "PLA",
  spool_id: 4,
  spool_name: "Natural",
  observed_at: "2026-11-02T11:36:01Z",
  stale: false,
};
export const sliceCatalog: SliceCatalog = {
  profiles: [
    sliceProfile,
    {
      ...sliceProfile,
      id: "fine",
      process: "0.16 mm Fine",
      defaults: { ...sliceDefaults, layer_height: 0.16 },
    },
  ],
  printers: [
    {
      id: 7,
      name: "Station 7",
      model: "X1C",
      profile_ids: ["x1c-standard"],
      feeds: [
        spool,
        { ...spool, material: "PETG", id: "a:1", label: "PETG", spool_name: "Green" },
        { ...spool, stale: true, id: "a:2", spool_name: "Red" },
      ],
    },
  ],
  filaments: [{ id: 12, name: "PLA White", material: "PLA", cost_per_kg: 22 }],
};
export function aSlice(overrides: Partial<SliceStatus> = {}): SliceStatus {
  return {
    id: "slice1",
    model_id: 1,
    source_file_id: 9,
    design_version_id: 52,
    stage: "completed",
    job_id: "worker1",
    revision_file_id: null,
    created_at: "2026-11-02T11:36:02Z",
    error: null,
    plan: {
      engine: sliceEngine,
      currency: "USD",
      target: null,
      profile: sliceProfile,
      warnings: [],
      model_id: 1,
      source_file_id: 9,
      source_sha256: sliceFile.sha256,
      design_version_id: 52,
      extras: [],
      configuration: {
        plate_number: 1,
        other_plates: [],
        engine_id: "orca",
        profile_id: sliceProfile.id,
        profile_sha256: sliceProfile.sha256,
        settings: sliceDefaults,
        objects: [{ source: 0, x: 0, y: 0, rx: 0, ry: 0, rz: 0, scale: 100 }],
        printer_id: null,
        feed_id: null,
        spool_id: null,
        filament_profile_id: null,
      },
    },
    result: {
      sha256: "e".repeat(64),
      seconds: 3900,
      grams: 38,
      layers: 240,
      filament_cost: 0.82,
      cost: {
        currency: "USD",
        material: 0.76,
        machine: 0.25,
        failure_allowance: 0.03,
        electricity: 0.08,
        total: 1.12,
        energy_kwh: 0.26,
      },
      warnings: [],
    },
    ...overrides,
  };
}
