import type { SliceProfile, SliceSettings } from "@/types/slicing";
import { settingValue, type Captured } from "./captured";
import { validateExpert } from "./expert";
import { fields, validSetting } from "./settings";
import {
  presetDocument,
  presetName,
  presetRecord,
  PresetError,
  type PresetDocument,
  type PresetValue,
} from "./preset-source";

export interface StoredPreset {
  name: string;
  profileId: string;
  json: string;
  capture: Captured | null;
}
export interface ReadyPreset extends StoredPreset {
  capture: Captured;
}
export interface PresetReview {
  preset: ReadyPreset;
  unknownKeys: string[];
  external: boolean;
  needsBase: boolean;
}

const format = "printstash.process";
const processFields = new Set<string>(fields.map((field) => field.key));
const identifier = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/;
const digest = /^[a-f0-9]{64}$/;

function matches(profiles: SliceProfile[], id: string, hash: string) {
  const found = profiles.filter((item) => item.id === id && item.sha256 === hash);
  return found.length === 1 ? found[0] : null;
}

function checkSettings(settings: SliceSettings, profile: SliceProfile) {
  if (Object.keys(settings).some((key) => key !== "expert" && !processFields.has(key)))
    throw new PresetError("presetUnsupported");
  const sparse: Partial<SliceSettings> = {};
  for (const field of fields) {
    const key = field.key;
    if (!validSetting(field, settings, profile)) throw new PresetError("presetUnsupported");
    if (settings[key] !== profile.defaults[key]) Object.assign(sparse, { [key]: settings[key] });
  }
  if (settings.expert !== undefined) {
    const expert = validateExpert(settings.expert, profile);
    if (!expert) throw new PresetError("presetUnsupported");
    const defaults = new Map(Object.entries(profile.expert_defaults ?? {}));
    const differences = Object.entries(expert).filter(
      ([key, value]) => defaults.get(key) !== value,
    );
    if (differences.length) sparse.expert = Object.fromEntries(differences);
  }
  return sparse;
}

export function customPreset({ name: raw, profile, settings }: Captured): ReadyPreset {
  const name = presetName(raw);
  if (!identifier.test(profile.id) || !digest.test(profile.sha256))
    throw new PresetError("presetParent");
  const inherits = { profile_id: profile.id, profile_sha256: profile.sha256 };
  const changes = checkSettings(settings, profile);
  const json = JSON.stringify({ format, version: 1, name, inherits, settings: changes }, null, 2);
  return {
    name,
    profileId: profile.id,
    json,
    capture: { name, profile, settings: { ...profile.defaults, ...changes } },
  };
}

// oxlint-disable anti-slop/no-runtime-typeof -- JSON preset values must match each approved setting's scalar type before reaching the editor.
function settingsFrom(row: PresetDocument, profile: SliceProfile, external: boolean) {
  let settings = { ...profile.defaults };
  for (const field of fields) {
    const key = field.key;
    if (!Object.hasOwn(row, key)) continue;
    const raw = row[key];
    const value = external && typeof raw === "string" ? settingValue(raw, field) : raw;
    if (value === null || typeof value !== typeof profile.defaults[key])
      throw new PresetError("presetUnsupported");
    settings = { ...settings, [key]: value };
    if (!validSetting(field, settings, profile)) throw new PresetError("presetUnsupported");
  }
  if (Object.hasOwn(row, "expert")) {
    const expert = validateExpert(row.expert, profile);
    if (!expert) throw new PresetError("presetUnsupported");
    settings.expert = expert;
  }
  return settings;
}

function nativePreset(row: PresetDocument, profiles: SliceProfile[], source: string): StoredPreset {
  const { name, inherits, settings } = row;
  if (
    row.format !== format ||
    row.version !== 1 ||
    typeof name !== "string" ||
    !presetRecord(settings) ||
    Object.keys(row).some(
      (key) => !["format", "version", "name", "inherits", "settings"].includes(key),
    )
  )
    throw new PresetError("presetInvalid");
  if (!presetRecord(inherits) || Object.keys(inherits).length !== 2)
    throw new PresetError("presetParent");
  const { profile_id: id, profile_sha256: hash } = inherits;
  if (
    typeof id !== "string" ||
    typeof hash !== "string" ||
    !identifier.test(id) ||
    !digest.test(hash)
  )
    throw new PresetError("presetParent");
  if (Object.keys(settings).some((key) => key !== "expert" && !processFields.has(key)))
    throw new PresetError("presetUnsupported");
  const profile = matches(profiles, id, hash);
  if (!profile) return { name: presetName(name), profileId: id, json: source, capture: null };
  return customPreset({ name, profile, settings: settingsFrom(settings, profile, false) });
}

const metadata = new Set([
  "type",
  "name",
  "inherits",
  "from",
  "version",
  "setting_id",
  "print_settings_id",
  "compatible_printers",
  "is_custom_defined",
  "instantiation",
]);

function expertValue(raw: PresetValue, base: string | number | boolean, key: string) {
  if (typeof raw !== "string" || typeof base === "string") return raw;
  if (typeof base === "boolean") {
    if (raw === "1" || raw === "0") return raw === "1";
    throw new PresetError("presetUnsupported");
  }
  const value = ["ironing_flow", "fan_min_speed", "fan_max_speed", "overhang_fan_speed"].includes(
    key,
  )
    ? raw.replace(/%$/, "")
    : raw;
  if (!/^\d+(?:\.\d+)?$/.test(value)) throw new PresetError("presetUnsupported");
  return Number(value);
}

function orcaPreset(row: PresetDocument, profile: SliceProfile): PresetReview {
  const { inherits, compatible_printers: printers } = row;
  const name = row.name ?? row.print_settings_id;
  if (typeof name !== "string") throw new PresetError("presetInvalid");
  const needsBase = inherits === undefined || inherits === "";
  if (
    (!needsBase && inherits !== profile.process) ||
    (printers !== undefined &&
      (!Array.isArray(printers) || (printers.length && !printers.includes(profile.machine)))) ||
    row.compatible_printers_condition
  )
    throw new PresetError("presetParent");
  const defaults = new Map(Object.entries(profile.expert_defaults ?? {}));
  const options: PresetDocument = {};
  const expert: PresetDocument = {};
  const unknownKeys: string[] = [];
  for (const [key, value] of Object.entries(row)) {
    if (metadata.has(key)) continue;
    const base = defaults.get(key);
    if (processFields.has(key)) options[key] = value;
    else if (base !== undefined) expert[key] = expertValue(value, base, key);
    else unknownKeys.push(key);
  }
  if (Object.keys(expert).length) options.expert = expert;
  if (!Object.keys(options).length) throw new PresetError("presetUnsupported");
  const settings = settingsFrom(options, profile, true);
  return {
    preset: customPreset({ name, profile, settings }),
    unknownKeys,
    needsBase,
    external: true,
  };
}
// oxlint-enable anti-slop/no-runtime-typeof

export function storedPreset(raw: string, profiles: SliceProfile[]) {
  return nativePreset(presetDocument(raw), profiles, raw);
}

export function importPreset(
  raw: string,
  profiles: SliceProfile[],
  current: SliceProfile,
): PresetReview {
  const row = presetDocument(raw);
  if (row.type === "process" && !Object.hasOwn(row, "format")) {
    const base = matches(profiles, current.id, current.sha256);
    if (!base) throw new PresetError("presetParent");
    return orcaPreset(row, base);
  }
  const preset = nativePreset(row, profiles, raw);
  if (!preset.capture) throw new PresetError("presetParent");
  return {
    preset: { ...preset, capture: preset.capture },
    external: false,
    needsBase: false,
    unknownKeys: [],
  };
}
