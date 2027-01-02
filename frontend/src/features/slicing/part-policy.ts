import type {
  FilamentSlot,
  SliceCapability,
  SliceModifier,
  SliceOverrides,
  SliceProfile,
  SliceSettings,
} from "@/types/slicing";
import { fitsPalette } from "./part-options";
import type { Piece } from "./placement";
import type { PlateBook } from "./plate-book";
import { fields, validSetting } from "./settings";

export type PartTab = "partSettings" | "partFilaments" | "partPaint" | "partModifiers";
type IssueKind =
  | "slotRepeated"
  | "slotStale"
  | "paletteStale"
  | "toolUnavailable"
  | "supportNeeded"
  | "boxOutside"
  | "partInvalid";
export interface PartIssue {
  kind: IssueKind;
  plate: number;
  object: number;
  tab: PartTab;
}

export const overrideKeys = [
  "wall_loops",
  "top_shell_layers",
  "bottom_shell_layers",
  "sparse_infill_density",
  "sparse_infill_pattern",
  "outer_wall_speed",
  "inner_wall_speed",
] as const satisfies readonly (keyof SliceOverrides)[];

export function availableFeatures(features: SliceCapability[], profile: SliceProfile) {
  return features.filter((item) =>
    item === "multicolor"
      ? profile.multicolor
      : item === "color_paint"
        ? profile.multicolor && features.includes("multicolor")
        : true,
  );
}

export function paletteProfiles(selected: SliceProfile, profiles: SliceProfile[]) {
  const primary = profiles.find((row) => row.id === selected.id && row.sha256 === selected.sha256);
  if (!primary?.multicolor) return [];
  return profiles.filter(
    (candidate) =>
      candidate.multicolor &&
      candidate.machine === primary.machine &&
      candidate.machine_model === primary.machine_model &&
      candidate.nozzle_mm === primary.nozzle_mm &&
      candidate.process === primary.process &&
      candidate.filament_diameter_mm === primary.filament_diameter_mm &&
      candidate.material === primary.material &&
      candidate.palette_compatibility_sha256 === primary.palette_compatibility_sha256,
  );
}

export function paletteSlot(profile: SliceProfile, color: string): FilamentSlot {
  return { profile_id: profile.id, profile_sha256: profile.sha256, color: color.toUpperCase() };
}

export function currentSlots(slots: FilamentSlot[], profile: SliceProfile) {
  if (!slots.length) return slots;
  const [first, ...rest] = slots;
  return first.profile_id === profile.id && first.profile_sha256 === profile.sha256
    ? slots
    : [paletteSlot(profile, first.color), ...rest];
}

export function modifierFits(item: Piece, box: SliceModifier, bed: SliceProfile["bed"]) {
  const { x, y, z, width, depth, height } = box;
  return (
    width > 0 &&
    depth > 0 &&
    height > 0 &&
    z >= height / 2 &&
    z + height / 2 <= bed.height &&
    z - height / 2 < item.height &&
    2 * Math.abs(x) < item.width + width &&
    2 * Math.abs(y) < item.depth + depth &&
    Math.abs(item.pose.x + x) + width / 2 <= bed.width / 2 &&
    Math.abs(item.pose.y + y) + depth / 2 <= bed.depth / 2 &&
    !bed.exclusions?.some(
      (zone) =>
        item.pose.x + x + width / 2 > zone.left &&
        item.pose.x + x - width / 2 < zone.right &&
        item.pose.y + y + depth / 2 > zone.front &&
        item.pose.y + y - depth / 2 < zone.back,
    )
  );
}

export function supportBox(kind: SliceModifier["kind"]) {
  return kind === "support_enforcer" || kind === "support_blocker";
}

function invalidOverrides(
  overrides: SliceOverrides,
  settings: SliceSettings,
  profile: SliceProfile,
) {
  const values = { ...settings, ...overrides };
  return Object.keys(overrides).some((key) => {
    const field = fields.find((field) => field.key === key);
    return !field || !overrideKeys.some((k) => k === key) || !validSetting(field, values, profile);
  });
}

export function partIssue(
  book: PlateBook,
  features: SliceCapability[],
  profile: SliceProfile,
  choices: SliceProfile[],
): PartIssue | null {
  const slots = book.filaments ?? [];
  const has = (feature: SliceCapability) => features.includes(feature);
  for (const { history, settings, number } of book.plates) {
    for (const [index, item] of history.present.items.entries()) {
      const { overrides, modifiers, colors, supports, filament } = item.pose;
      const issue = (kind: IssueKind, tab: PartTab) => ({
        kind,
        tab,
        plate: number,
        object: index + 1,
      });
      if (overrides && Object.keys(overrides).length) {
        if (!has("object_settings")) return issue("toolUnavailable", "partSettings");
        if (invalidOverrides(overrides, settings, profile))
          return issue("partInvalid", "partSettings");
      }
      if ((filament ?? 1) > 1 && !has("multicolor"))
        return issue("toolUnavailable", "partFilaments");
      if (colors?.length && !has("color_paint")) return issue("toolUnavailable", "partPaint");
      if (!fitsPalette([item], slots.length)) return issue("paletteStale", "partFilaments");
      if (supports?.length) {
        if (!has("support_paint")) return issue("toolUnavailable", "partPaint");
        if (!settings.enable_support) return issue("supportNeeded", "partPaint");
      }
      for (const box of modifiers ?? []) {
        if (!has("modifiers")) return issue("toolUnavailable", "partModifiers");
        if (!modifierFits(item, box, profile.bed)) return issue("boxOutside", "partModifiers");
        if (supportBox(box.kind) && !settings.enable_support)
          return issue("supportNeeded", "partModifiers");
        if (
          box.kind === "modifier" &&
          (!box.overrides ||
            !Object.keys(box.overrides).length ||
            invalidOverrides(box.overrides, settings, profile))
        )
          return issue("partInvalid", "partModifiers");
      }
    }
  }
  const palette = { tab: "partFilaments" as const, plate: book.selected, object: 1 };
  if (slots.length && !has("multicolor")) return { ...palette, kind: "toolUnavailable" };
  if (
    slots
      .slice(1)
      .some(
        (slot) =>
          !choices.some((p) => p.id === slot.profile_id && p.sha256 === slot.profile_sha256),
      )
  )
    return { ...palette, kind: "paletteStale" };
  return null;
}
