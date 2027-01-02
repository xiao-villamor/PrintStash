import type {
  ImportManifest,
  SliceProfile,
  SliceCatalog,
  SlicingEngine,
  SliceSettings,
  Pose,
  FilamentSlot,
} from "@/types/slicing";
import { conflictingFans, supportedExpert } from "./expert";
import { availableFeatures, paletteProfiles, paletteSlot, partIssue } from "./part-policy";
import { createBook } from "./plate-book";
import { fields, validSetting } from "./settings";
import type { LoadedProject } from "./sources";

function same(first: string | null, second: string) {
  return first !== null && first.trim().toLowerCase() === second.trim().toLowerCase();
}

export function chooseImportProfile(manifest: ImportManifest, profiles: SliceProfile[]) {
  const primary = manifest.filaments[0];
  const material = manifest.filaments.find((slot) => slot.material !== null)?.material ?? null;
  const rank = (profile: SliceProfile) =>
    Number(same(manifest.printer_model, profile.machine_model)) * 32 +
    Number(profile.nozzle_mm === manifest.nozzle_mm) * 16 +
    Number(same(material, profile.material)) * 8 +
    Number(manifest.filaments.length > 1 && profile.multicolor === true) * 4 +
    Number(same(manifest.process, profile.process)) * 2 +
    Number(same(primary?.name ?? null, profile.filament));
  return profiles.reduce((best, candidate) => (rank(candidate) > rank(best) ? candidate : best));
}

function geometry({ x, y, rx, ry, rz, scale }: Pose) {
  return { x, y, rx, ry, rz, scale };
}

function applySettings(
  base: SliceSettings,
  source: Partial<SliceSettings>,
  profile: SliceProfile,
  notices: Set<string>,
): SliceSettings {
  let result = base;
  for (const [key, value] of Object.entries(source)) {
    if (key === "expert") {
      const checked = supportedExpert(value, profile);
      if (!checked?.complete) notices.add("import_settings");
      if (!checked) continue;
      const { edits } = checked;
      if (conflictingFans({ ...profile.expert_defaults, ...result.expert, ...edits })) {
        delete edits.fan_min_speed;
        delete edits.fan_max_speed;
        notices.add("import_settings");
      }
      if (Object.keys(edits).length) result = { ...result, expert: { ...result.expert, ...edits } };
      continue;
    }
    const field = fields.find((item) => item.key === key);
    const candidate = { ...result, [key]: value };
    if (field && validSetting(field, candidate, profile)) result = candidate;
    else notices.add("import_settings");
  }
  return result;
}

function resolvePalette(
  manifest: ImportManifest,
  profile: SliceProfile,
  choices: SliceProfile[],
  notices: Set<string>,
) {
  const slots: FilamentSlot[] = [];
  for (const [index, slot] of manifest.filaments.entries()) {
    if (
      slot.slot !== index + 1 ||
      (slot.material !== null && !same(slot.material, profile.material))
    )
      return null;
    const candidates = choices.filter((item) => same(slot.name, item.filament));
    const match =
      index === 0 ||
      slot.material === null ||
      same(slot.name, profile.filament) ||
      candidates.length !== 1
        ? profile
        : candidates[0];
    if (slot.material !== null && !same(slot.name, match.filament)) notices.add("import_materials");
    if (!slot.color) {
      if (manifest.filaments.length > 1) return null;
      continue;
    }
    if (!profile.multicolor && manifest.filaments.length === 1) {
      notices.add("import_materials");
      continue;
    }
    slots.push(paletteSlot(match, slot.color));
  }
  return slots;
}

export function prepareProject(
  data: LoadedProject,
  profile: SliceProfile,
  catalog: SliceCatalog,
  engine: SlicingEngine,
  mode: "geometry" | "project",
) {
  const { manifest, pieces } = data;
  const notices = new Set(manifest.warnings);
  if (mode === "geometry") {
    const stripped = pieces.map((plate) => ({
      ...plate,
      items: plate.items.map((item) => ({ ...item, pose: geometry(item.pose) })),
    }));
    return {
      book: createBook(stripped, profile.defaults, null),
      incompatible: false,
      notices: [...notices],
    };
  }
  const book = createBook(pieces, profile.defaults, null);
  if (manifest.process && !same(manifest.process, profile.process)) notices.add("import_settings");
  const common = applySettings(profile.defaults, manifest.settings, profile, notices);
  for (const plate of book.plates) {
    const source = manifest.plates.find((item) => item.number === plate.number);
    if (!source) throw new RangeError("slicing_invalid_plate");
    plate.settings = applySettings(common, source.settings, profile, notices);
  }
  const choices = paletteProfiles(profile, catalog.profiles);
  const slots = resolvePalette(manifest, profile, choices, notices);
  if (slots?.length) book.filaments = slots;
  const issue = partIssue(
    book,
    availableFeatures(engine.capabilities ?? [], profile),
    profile,
    choices,
  );
  const incompatible =
    slots === null ||
    (manifest.nozzle_mm !== null && manifest.nozzle_mm !== profile.nozzle_mm) ||
    (manifest.printer_model !== null && !same(manifest.printer_model, profile.machine_model)) ||
    (issue !== null && issue.kind !== "supportNeeded" && issue.kind !== "boxOutside");
  return { book, incompatible, notices: [...notices] };
}
