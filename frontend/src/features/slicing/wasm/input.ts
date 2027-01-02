import { Quaternion, Vector3 } from "three";
import { sha256Blob } from "@/lib/artifact-upload";
import { ApiError } from "@/lib/errors";
import type { SliceProfile, SliceSettings } from "@/types/slicing";
import { fields, validSetting } from "../settings";
import { presetRecord, type PresetDocument, type PresetValue } from "../preset-source";
import {
  atPose,
  inspectPlate,
  maxObjects,
  maxTriangles,
  printableBed,
  triangleCount,
  type Piece,
} from "../placement";

export interface BrowserPlate {
  items: Piece[];
  profile: SliceProfile;
  settings: SliceSettings;
}

const maxPresetBytes = 128 * 1024;

function stale() {
  return new ApiError(409, "slicing_profile_changed", "");
}

function unavailable() {
  return new ApiError(503, "slicing_unavailable", "");
}

export function presetFile(id: string) {
  switch (id) {
    case "bbl-x1c-0.4":
      return "bbl-x1c-0.4.json";
    case "muon3d-m1-0.4":
      return "muon3d-m1-0.4.json";
    default:
      throw stale();
  }
}

async function readProfile(response: Response) {
  if (!response.body || Number(response.headers.get("content-length")) > maxPresetBytes)
    throw unavailable();
  const stream = response.body.getReader();
  const bytes = new Uint8Array(maxPresetBytes);
  let length = 0;
  try {
    for (;;) {
      const { value, done } = await stream.read();
      if (done) break;
      if (length + value.length > maxPresetBytes) {
        await stream.cancel();
        throw unavailable();
      }
      bytes.set(value, length);
      length += value.length;
    }
  } finally {
    stream.releaseLock();
  }
  if (!length) throw unavailable();
  return new Blob([bytes.subarray(0, length)]);
}

function withoutScripts(preset: PresetDocument) {
  const script = preset.post_process;
  if (script && (!Array.isArray(script) || script.length)) throw stale();
  for (const key of Object.keys(preset)) {
    if (key.startsWith("print_host") || key.startsWith("printhost_") || key === "bbl_use_printhost")
      delete preset[key];
  }
}

function matchesVector(value: PresetValue, ...expected: string[]) {
  return (
    Array.isArray(value) &&
    value.length === expected.length &&
    expected.every((item, index) => value[index] === item)
  );
}

export async function readConfigs(
  response: Response,
  profile: SliceProfile,
  patch: Map<string, string>,
) {
  const blob = await readProfile(response);
  if ((await sha256Blob(blob)) !== profile.sha256) throw stale();
  const data: PresetValue = JSON.parse(await blob.text());
  if (!presetRecord(data)) throw stale();
  const { machine, process, filaments } = data;
  if (
    !presetRecord(machine) ||
    !presetRecord(process) ||
    !Array.isArray(filaments) ||
    filaments.length !== 1 ||
    !presetRecord(filaments[0])
  )
    throw stale();
  const filament = filaments[0];
  const { width, depth, height } = profile.bed;
  if (
    machine.name !== profile.machine ||
    machine.printer_model !== profile.machine_model ||
    machine.printable_height !== String(height) ||
    !matchesVector(
      machine.printable_area,
      "0x0",
      width + "x0",
      width + "x" + depth,
      "0x" + depth,
    ) ||
    !matchesVector(machine.nozzle_diameter, String(profile.nozzle_mm)) ||
    filament.name !== profile.filament ||
    !matchesVector(filament.filament_type, profile.material) ||
    !matchesVector(filament.filament_diameter, String(profile.filament_diameter_mm)) ||
    process.name !== profile.process ||
    process.initial_layer_print_height !== String(profile.initial_layer_height_mm)
  )
    throw stale();
  for (const preset of [machine, process, filament]) withoutScripts(preset);
  for (const [key, value] of patch) {
    const original = process[key];
    process[key] = Array.isArray(original) ? original.map(() => value) : value;
  }
  return { machine, process, filaments: [filament] };
}

function edits(settings: SliceSettings, profile: SliceProfile) {
  const patch = new Map<string, string>();
  for (const field of fields) {
    const value = settings[field.key];
    if (
      !validSetting(field, settings, profile) ||
      (field.kind === "number" && !Number.isFinite(value))
    )
      throw new ApiError(422, "slicing_incompatible", "");
    const text = field.kind === "flag" ? String(Number(value)) : String(value);
    patch.set(field.key, field.key === "sparse_infill_density" ? text + "%" : text);
  }
  if (
    Object.keys(settings).some(
      (key) => !patch.has(key) && !(key === "expert" && settings.expert === undefined),
    )
  )
    throw new ApiError(422, "slicing_incompatible", "");
  return patch;
}

function place(item: Piece, profile: SliceProfile, index: number) {
  const rotation = new Quaternion().setFromEuler(item.rotation);
  const { x, y, scale } = item.pose;
  const offset = new Vector3(
    profile.bed.width / 2 + x,
    profile.bed.depth / 2 + y,
    item.height / 2,
  ).sub(item.center);
  const point = new Vector3();
  const source = item.source.positions;
  const positions = new Float32Array(source.length);
  for (let i = 0; i < positions.length; i += 3) {
    point
      .fromArray(source, i)
      .applyQuaternion(rotation)
      .multiplyScalar(scale / 100)
      .add(offset)
      .toArray(positions, i);
  }
  return { name: "object-" + (index + 1) + ".stl", mesh: { positions } };
}

export function preparePlate({ items, profile, settings }: BrowserPlate) {
  const file = presetFile(profile.id);
  const patch = edits(settings, profile);
  const invalid = new ApiError(422, "slicing_invalid_plate", "");
  if (!items.length || items.length > maxObjects || triangleCount(items) > maxTriangles)
    throw invalid;
  const objects = items.map(({ source, pose }) => {
    if (
      (pose.filament ?? 1) !== 1 ||
      pose.colors?.length ||
      pose.modifiers?.length ||
      pose.supports?.length ||
      (pose.overrides && Object.keys(pose.overrides).length)
    )
      throw new ApiError(422, "slicing_incompatible", "");
    if (
      !(source.positions instanceof Float32Array) ||
      !(source.positions.buffer instanceof ArrayBuffer)
    )
      throw invalid;
    try {
      return atPose(source, pose);
    } catch {
      throw invalid;
    }
  });
  if (inspectPlate(objects, printableBed(profile, settings))) throw invalid;
  return { file, patch, objects: objects.map((item, index) => place(item, profile, index)) };
}
