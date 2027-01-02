/** Only approved, digest-bound process settings may leave the import review as a preset. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { sliceDefaults, sliceProfile } from "@/test-support/slicing";
import type { PresetValue } from "../preset-source";
import { customPreset, importPreset, storedPreset } from "../preset-process";

const profile = {
  ...sliceProfile,
  expert_defaults: { top_shell_thickness: 1, ironing_flow: 15, support_on_build_plate_only: false },
};
const profiles = [profile];
const capture = { name: "Studio quality", profile, settings: { ...sliceDefaults, wall_loops: 4 } };
const base = { profile_id: profile.id, profile_sha256: profile.sha256 };
const native = {
  format: "printstash.process",
  version: 1,
  name: capture.name,
  inherits: base,
  settings: { wall_loops: 4 },
};
const orca = {
  type: "process",
  inherits: profile.process,
  name: "My PLA",
  compatible_printers: [profile.machine],
  wall_loops: "3",
};
interface Fixture {
  [key: string]: PresetValue | Fixture | undefined;
}
function review(doc: Fixture) {
  return importPreset(JSON.stringify(doc), profiles, profile);
}

describe("PrintStash process files", () => {
  it("binds a native preset to the exact approved digest", () => {
    const preset = customPreset(capture);
    expect(JSON.parse(preset.json)).toEqual(native);
    expect(review(native).preset.capture).toEqual(capture);
    expect(review(native).unknownKeys).toEqual([]);
    expect(storedPreset(preset.json, profiles).capture).toEqual(capture);
  });
  it("rejects unverified native inheritance", () => {
    for (const inherits of [
      undefined,
      { profile_id: base.profile_id },
      { ...base, profile_sha256: "d".repeat(64) },
      { ...base, profile_id: "anonymous" },
      { ...base, inherits: "external" },
    ])
      expect(() => review({ ...native, inherits })).toThrow("presetParent");
    expect(() => importPreset(JSON.stringify(native), [profile, profile], profile)).toThrow(
      "presetParent",
    );
  });
  it("rejects unsupported native settings", () => {
    for (const settings of [
      { line_spacing: 0.4 },
      { wall_loops: 0 },
      { brim_width: "8" },
      { enable_support: "0" },
      { layer_height: 0.19 },
      { sparse_infill_pattern: "unsafe" },
      { wall_loops: 2.5 },
      { expert: { unsupported: 4 } },
      { brim_width: null },
    ])
      expect(() => review({ ...native, settings })).toThrow("presetUnsupported");
    expect(() => review({ ...native, version: 2 })).toThrow("presetInvalid");
    expect(() => review({ ...native, unexpected: true })).toThrow("presetInvalid");
    expect(() =>
      customPreset({ ...capture, settings: { ...capture.settings, wall_loops: Number.NaN } }),
    ).toThrow("presetUnsupported");
  });
  it("validates sparse expert values against the approved profile", () => {
    const settings = {
      ...native.settings,
      expert: { top_shell_thickness: 0.56, ironing_flow: 25 },
    };
    const imported = review({ ...native, settings });
    expect(imported.preset.capture.settings.expert).toEqual(settings.expert);
    expect(JSON.parse(imported.preset.json).settings).toEqual(settings);
    expect(() => review({ ...native, settings: { expert: { top_shell_thickness: 11 } } })).toThrow(
      "presetUnsupported",
    );
    expect(() => review({ ...native, settings: { expert: { fan_min_speed: 15 } } })).toThrow(
      "presetUnsupported",
    );
  });
});
describe("Orca process imports", () => {
  it("normalizes Orca process values for review", () => {
    const result = review({
      ...orca,
      enable_support: "1",
      sparse_infill_density: "22%",
      brim_width: "3.5",
      top_shell_thickness: "0.6",
      ironing_flow: "20%",
      support_on_build_plate_only: "1",
    });
    expect(result.external).toBe(true);
    expect(result.unknownKeys).toEqual([]);
    expect(result.preset.capture.settings).toEqual({
      ...sliceDefaults,
      wall_loops: 3,
      brim_width: 3.5,
      enable_support: true,
      sparse_infill_density: 22,
      expert: { top_shell_thickness: 0.6, ironing_flow: 20, support_on_build_plate_only: true },
    });
    expect(JSON.parse(result.preset.json).inherits).toEqual(base);
  });
  it("reports every unsupported Orca option", () => {
    const reviewable = review({
      ...orca,
      inherits: "",
      line_width: "0.48",
      wall_sequence: "outer wall first",
    });
    expect(reviewable.unknownKeys).toEqual(["line_width", "wall_sequence"]);
    expect(reviewable.needsBase).toBe(true);
    expect(JSON.parse(reviewable.preset.json).settings).toEqual({ wall_loops: 3 });
    expect(() => review({ ...orca, wall_loops: undefined, line_width: "0.5" })).toThrow(
      "presetUnsupported",
    );
  });
  it("rejects a process for another machine", () => {
    for (const changes of [
      { inherits: "another preset" },
      { compatible_printers: ["Other"] },
      { type: "machine" },
      { type: "filament" },
      { inherits: { id: profile.id } },
      { wall_loops: "12" },
      { layer_height: "0.999" },
      { compatible_printers_condition: "printer_model == xyz" },
    ])
      expect(() => review({ ...orca, ...changes })).toThrow(/preset(?:Invalid|Unsupported|Parent)/);
    expect(() =>
      importPreset(JSON.stringify(orca), [{ ...profile, sha256: "f".repeat(64) }], profile),
    ).toThrow("presetParent");
  });
});
