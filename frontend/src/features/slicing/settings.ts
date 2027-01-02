import type { SliceProfile, SliceSettings } from "@/types/slicing";

type FieldsOf<T> = {
  [K in keyof SliceSettings]-?: SliceSettings[K] extends T ? K : never;
}[keyof SliceSettings];
type Numeric = Exclude<FieldsOf<number>, "layer_height">;
type Setting =
  | { kind: "number"; key: Numeric; min: number; max: number; unit?: "mm/s" | "%" | "°" | "mm" }
  | { kind: "flag"; key: FieldsOf<boolean> }
  | { kind: "height"; key: "layer_height" }
  | {
      [K in FieldsOf<string>]: { kind: "select"; key: K; choices: SliceSettings[K][] };
    }[FieldsOf<string>];

export const groups = ["quality", "strength", "speed", "support", "other"] as const;
export type Group = (typeof groups)[number];
export const settings = {
  quality: [
    { key: "layer_height", kind: "height" },
    { key: "seam_position", kind: "select", choices: ["aligned", "nearest", "random", "back"] },
    { key: "wall_generator", kind: "select", choices: ["classic", "arachne"] },
    { key: "enable_arc_fitting", kind: "flag" },
  ],
  strength: [
    { key: "wall_loops", kind: "number", min: 1, max: 8 },
    { key: "top_shell_layers", kind: "number", min: 0, max: 20 },
    { key: "bottom_shell_layers", kind: "number", min: 0, max: 20 },
    { key: "sparse_infill_density", kind: "number", min: 0, max: 80, unit: "%" },
    {
      key: "sparse_infill_pattern",
      kind: "select",
      choices: ["crosshatch", "grid", "gyroid", "rectilinear", "honeycomb"],
    },
  ],
  speed: [
    { key: "initial_layer_speed", kind: "number", min: 1, max: 400, unit: "mm/s" },
    { key: "outer_wall_speed", kind: "number", min: 1, max: 400, unit: "mm/s" },
    { key: "inner_wall_speed", kind: "number", min: 1, max: 400, unit: "mm/s" },
    { key: "sparse_infill_speed", kind: "number", min: 1, max: 400, unit: "mm/s" },
  ],
  support: [
    { key: "enable_support", kind: "flag" },
    { key: "support_type", kind: "select", choices: ["tree(auto)", "normal(auto)"] },
    { key: "support_threshold_angle", kind: "number", min: 0, max: 90, unit: "°" },
  ],
  other: [
    {
      key: "brim_type",
      kind: "select",
      choices: ["auto_brim", "no_brim", "outer_only", "inner_only"],
    },
    { key: "brim_width", kind: "number", min: 0, max: 30, unit: "mm" },
    { key: "skirt_loops", kind: "number", min: 0, max: 20 },
  ],
} satisfies Record<Group, Setting[]>;

export type ProcessSetting = Setting;
export const fields = groups.flatMap<Setting>((group) => settings[group]);

export function validSetting(setting: Setting, values: SliceSettings, profile: SliceProfile) {
  switch (setting.kind) {
    case "number": {
      const value = values[setting.key];
      return (
        value >= setting.min &&
        value <= setting.max &&
        (setting.key === "brim_width" || Number.isInteger(value))
      );
    }
    case "flag":
      return values[setting.key] === true || values[setting.key] === false;
    case "height":
      return profile.layer_heights_mm.includes(values.layer_height);
    case "select":
      return setting.choices.some((choice) => choice === values[setting.key]);
  }
}
