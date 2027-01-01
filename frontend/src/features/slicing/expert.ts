import type { ExpertSettings, SliceProfile, SliceSettings } from "@/types/slicing";
import type { Group } from "./settings";

type Key = keyof ExpertSettings;
type Numeric = {
  kind: "number";
  min: number;
  max: number;
  step: 1 | 0.01;
  unit?: "mm" | "mm/s" | "%" | "mm/s²";
  inherit?: boolean;
};
type Option =
  | Numeric
  | { kind: "filament" }
  | { kind: "flag" }
  | { kind: "select"; choices: readonly string[] };
const speed: Numeric = { kind: "number", min: 1, max: 400, step: 1, unit: "mm/s" };
const percentage: Numeric = { kind: "number", min: 0, max: 100, step: 1, unit: "%" };
const layers: Numeric = { kind: "number", min: 0, max: 10, step: 1 };
const distance: Numeric = { kind: "number", min: 0, max: 2, step: 0.01, unit: "mm" };
const surface = {
  kind: "select",
  choices: ["monotonicline", "monotonic", "rectilinear", "concentric"],
} as const;

export const expertGroups = {
  quality: [
    "initial_layer_print_height",
    "ironing_type",
    "ironing_flow",
    "ironing_spacing",
    "ironing_speed",
  ],
  strength: [
    "top_shell_thickness",
    "top_surface_pattern",
    "bottom_shell_thickness",
    "bottom_surface_pattern",
  ],
  speed: [
    "initial_layer_infill_speed",
    "top_surface_speed",
    "default_acceleration",
    "initial_layer_acceleration",
    "outer_wall_acceleration",
    "inner_wall_acceleration",
  ],
  support: [
    "support_filament",
    "support_interface_filament",
    "support_on_build_plate_only",
    "support_top_z_distance",
    "support_bottom_z_distance",
    "support_object_xy_distance",
    "support_interface_top_layers",
    "support_interface_bottom_layers",
    "support_speed",
    "support_interface_speed",
  ],
  other: ["close_fan_the_first_x_layers", "fan_min_speed", "fan_max_speed", "overhang_fan_speed"],
} satisfies Record<Group, Key[]>;

export function expertOptions(profile: SliceProfile) {
  const [min, max] = profile.initial_layer_height_range_mm ?? [0.08, 0.4];
  const acceleration: Numeric = {
    kind: "number",
    min: 100,
    max: profile.max_acceleration_mm_s2 ?? 20000,
    step: 1,
    unit: "mm/s²",
  };
  return {
    initial_layer_print_height: { ...distance, min, max },
    initial_layer_infill_speed: speed,
    initial_layer_acceleration: acceleration,
    close_fan_the_first_x_layers: { ...layers, max: 50 },
    fan_min_speed: percentage,
    fan_max_speed: percentage,
    overhang_fan_speed: percentage,
    top_shell_thickness: { ...distance, max: 10 },
    bottom_shell_thickness: { ...distance, max: 10 },
    top_surface_pattern: surface,
    bottom_surface_pattern: surface,
    top_surface_speed: speed,
    default_acceleration: acceleration,
    outer_wall_acceleration: acceleration,
    inner_wall_acceleration: { ...acceleration, inherit: true },
    support_filament: { kind: "filament" },
    support_interface_filament: { kind: "filament" },
    support_on_build_plate_only: { kind: "flag" },
    support_top_z_distance: distance,
    support_bottom_z_distance: distance,
    support_object_xy_distance: { ...distance, max: 5 },
    support_interface_top_layers: layers,
    support_interface_bottom_layers: layers,
    support_speed: speed,
    support_interface_speed: speed,
    ironing_type: { kind: "select", choices: ["no ironing", "top", "topmost", "solid"] as const },
    ironing_flow: { ...percentage, min: 1 },
    ironing_spacing: { ...distance, min: 0.05, max: 1 },
    ironing_speed: { ...speed, max: 200 },
  } satisfies Record<Key, Option>;
}

export function validExpertValue(setting: Option, value: unknown): boolean {
  switch (setting.kind) {
    case "filament":
      return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 4;
    case "flag":
      return typeof value === "boolean";
    case "select":
      return typeof value === "string" && setting.choices.includes(value);
    case "number":
      return (
        (setting.inherit === true && value === 0) ||
        (typeof value === "number" &&
          value >= setting.min &&
          value <= setting.max &&
          (setting.step === 1
            ? Number.isInteger(value)
            : Math.abs(value * 100 - Math.round(value * 100)) < 1e-8))
      );
  }
}

export function supportSlot(values: SliceSettings) {
  return Math.max(
    values.expert?.support_filament ?? 0,
    values.expert?.support_interface_filament ?? 0,
  );
}

export function invalidSupportSlot(values: SliceSettings, count: number) {
  return supportSlot(values) > (values.enable_support ? count : 0);
}

export function conflictingFans(values: ExpertSettings) {
  return (values.fan_min_speed ?? 0) > (values.fan_max_speed ?? 100);
}

export function validateExpert(raw: unknown, profile: SliceProfile): ExpertSettings | null {
  const defaults = profile.expert_defaults;
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || !defaults) return null;
  const fields = Object.entries(raw);
  const options = expertOptions(profile);
  if (
    !fields.length ||
    fields.some(
      ([key, value]) =>
        !Object.hasOwn(options, key) ||
        !Object.hasOwn(defaults, key) ||
        !validExpertValue(options[key as Key], value),
    )
  )
    return null;
  const edits: ExpertSettings = Object.fromEntries(fields);
  return conflictingFans({ ...profile.expert_defaults, ...edits }) ? null : edits;
}
