import type { FileRead } from "@/types";
import type { SlicerProfileRead } from "@/types/slicer-profiles";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import { fields, validSetting, type ProcessSetting } from "./settings";

export interface Captured {
  profile: SliceProfile;
  settings: SliceSettings;
  name: string;
}

const required = new Set(["layer_height", "sparse_infill_density", "wall_loops", "enable_support"]);

export function settingValue(raw: string, field: ProcessSetting) {
  if (field.kind === "flag") {
    if (raw === "1") return true;
    if (raw === "0") return false;
    return null;
  }
  if (field.kind === "select") return field.choices.find((choice) => choice === raw) ?? null;
  const number = field.key === "sparse_infill_density" ? raw.replace(/%$/, "") : raw;
  if (!/^\d+(?:\.\d+)?$/.test(number)) return null;
  return Number(number);
}

export function capturedSettings(
  file: FileRead,
  revisions: FileRead[],
  captured: SlicerProfileRead,
  profiles: SliceProfile[],
): Captured | null {
  const revision = revisions.find(
    (item) =>
      item.id === captured.file_id &&
      item.file_type === "gcode" &&
      item.model_id === file.model_id &&
      item.design_version_id === file.design_version_id,
  );
  if (!revision || captured.model_id !== file.model_id) return null;
  const { printer, filament, process } = captured.settings;
  const matches = profiles.filter(
    (item) =>
      item.machine === printer.printer_settings_id &&
      String(item.nozzle_mm) === printer.nozzle_diameter &&
      item.process === process.print_settings_id &&
      [item.filament, JSON.stringify(item.filament), JSON.stringify([item.filament])].includes(
        filament.filament_settings_id,
      ),
  );
  const [profile] = matches;
  if (!profile || matches.length !== 1) return null;
  let settings = profile.defaults;
  for (const field of fields) {
    const raw = process[field.key];
    if (!raw && !required.has(field.key)) continue;
    if (!raw) return null;
    const value = settingValue(raw, field);
    if (value === null) return null;
    settings = { ...settings, [field.key]: value };
    if (!validSetting(field, settings, profile)) return null;
  }
  return { profile, settings, name: revision.revision_label || revision.original_filename };
}
