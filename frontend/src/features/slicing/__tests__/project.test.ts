/** A 3MF can carry multiple positioned meshes and settings unsupported by the active provider. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import { sliceCatalog, sliceEngine, sliceProfile } from "@/test-support/slicing";
import type { ImportManifest, SlicingEngine } from "@/types/slicing";
import { atPose, origin } from "../placement";
import { snapshot } from "../plate-book";
import type { LoadedProject } from "../sources";
import { chooseImportProfile, prepareProject } from "../project";

const engine: SlicingEngine = {
  ...sliceEngine,
  capabilities: ["multicolor", "modifiers", "object_settings", "support_paint", "color_paint"],
};
const profile = { ...sliceProfile, multicolor: true };
const catalog = { ...sliceCatalog, profiles: [profile] };
const colors = ["#DDEEFF", "#884411"];

function imported(): LoadedProject {
  const part = (index: number) => ({
    name: "Part " + index,
    sha256: String(index).repeat(64),
    size_bytes: 684,
    triangles: 12,
    width: 10,
    depth: 10,
    height: 10,
  });
  const first = {
    ...origin,
    x: -23,
    overrides: { wall_loops: 4 },
    colors: [{ first: 1, last: 1, filament: 2 }],
  };
  const second = {
    ...origin,
    x: 28,
    filament: 2,
    supports: [{ first: 0, last: 0, mode: "block" as const }],
  };
  const manifest: ImportManifest = {
    format: "3mf",
    source_sha256: "a".repeat(64),
    units: "millimeter",
    printer_model: profile.machine_model,
    nozzle_mm: 0.4,
    process: profile.process,
    settings: { wall_loops: 3 },
    filaments: colors.map((color, i) => ({
      slot: i + 1,
      name: profile.filament,
      material: "PLA",
      color,
    })),
    parts: [part(0), part(1)],
    plates: [
      { number: 1, name: "Plate A", objects: [{ source: 0, ...first }], settings: {} },
      {
        number: 2,
        name: "Plate B",
        objects: [{ source: 1, ...second }],
        settings: { wall_loops: 5, enable_support: true },
      },
    ],
    warnings: ["import_metadata"],
    requires_confirmation: true,
  };
  return {
    project: {
      format: "3mf",
      manifest_sha256: "c".repeat(64),
      parts: manifest.parts.map((p) => p.sha256),
      acknowledged: false,
    },
    manifest,
    pieces: [first, second].map((pose, index) => ({
      number: index + 1,
      items: [
        atPose(
          {
            name: "Part " + index,
            partIndex: index,
            file: null,
            positions: boxSoup([0, 0, 0], [10, 10, 10]),
          },
          pose,
        ),
      ],
    })),
  };
}

describe("Project import", () => {
  it("keeps the approved settings of each plate", () => {
    const result = prepareProject(imported(), profile, catalog, engine, "project");
    const layout = snapshot(result.book);
    expect(result.incompatible).toBe(false);
    expect(layout.settings.wall_loops).toBe(3);
    expect(layout.other_plates[0].settings.wall_loops).toBe(5);
    expect(layout.objects[0]).toMatchObject({
      source: 0,
      x: -23,
      overrides: { wall_loops: 4 },
      colors: [{ first: 1, last: 1, filament: 2 }],
    });
    expect(layout.other_plates[0].objects[0]).toMatchObject({
      source: 1,
      x: 28,
      filament: 2,
      supports: [{ first: 0, last: 0, mode: "block" }],
    });
    expect(layout.filaments?.map((item) => item.color)).toEqual(colors);
    expect(layout.files).toEqual([]);
  });

  it.each(["engine", "nozzle", "material", "color", "machine"])(
    "requires a choice when full fidelity is unavailable",
    (issue) => {
      const data = imported();
      if (issue === "nozzle") data.manifest.nozzle_mm = 0.6;
      if (issue === "machine") data.manifest.printer_model = "Other";
      if (issue === "material") data.manifest.filaments[1].material = "PETG";
      if (issue === "color") data.manifest.filaments[1].color = null;
      const result = prepareProject(
        data,
        profile,
        catalog,
        issue === "engine" ? sliceEngine : engine,
        "project",
      );
      expect(result.incompatible).toBe(true);
    },
  );

  it("uses geometry alone only after explicit selection", () => {
    const data = imported();
    const result = prepareProject(data, profile, catalog, sliceEngine, "geometry");
    const layout = snapshot(result.book);
    expect(result.incompatible).toBe(false);
    expect(layout.filaments).toBeUndefined();
    expect(layout.objects).toEqual([{ source: 0, ...origin, x: -23 }]);
    expect(layout.other_plates[0].objects).toEqual([{ source: 1, ...origin, x: 28 }]);
    expect(layout.settings).toEqual(profile.defaults);
    expect(data.pieces[0].items[0].pose.colors).toHaveLength(1);
  });

  it("leaves an incompatible setting out with a warning", () => {
    const data = imported();
    data.manifest.settings = { ...JSON.parse('{"unknown":"ignored"}'), layer_height: 0.28 };
    const result = prepareProject(
      data,
      { ...profile, layer_heights_mm: [0.2] },
      catalog,
      engine,
      "project",
    );
    expect(result.notices).toContain("import_settings");
    expect(snapshot(result.book).settings).toEqual(profile.defaults);
  });

  it("ranks verified multicolor above a profile without that capability", () => {
    const options = [{ ...sliceProfile, id: "single" }, profile];
    expect(chooseImportProfile(imported().manifest, options)).toBe(profile);
  });
  it("prefers the matching machine with the requested process", () => {
    const choices = [{ ...profile, process: "Other" }, { ...profile, nozzle_mm: 0.6 }, profile];
    expect(chooseImportProfile(imported().manifest, choices)).toBe(profile);
  });

  it("pins every same-name slot to the chosen surface", () => {
    const textured = { ...profile, id: "textured", sha256: "d".repeat(64) };
    const profiles = [profile, textured];
    const result = prepareProject(
      imported(),
      textured,
      { ...catalog, profiles },
      engine,
      "project",
    );
    expect(result.incompatible).toBe(false);
    expect(result.book.filaments).toEqual(
      colors.map((color) => ({
        color,
        profile_id: textured.id,
        profile_sha256: textured.sha256,
      })),
    );
  });
  it("chooses a matching verified variant for a named secondary filament", () => {
    const data = imported();
    const primary = { ...profile, palette_compatibility_sha256: "1".repeat(64) };
    const secondary = { ...primary, id: "silk", filament: "PLA Silk", sha256: "2".repeat(64) };
    data.manifest.filaments[1].name = secondary.filament;
    const profiles = [
      { ...secondary, id: "other", palette_compatibility_sha256: "3".repeat(64) },
      primary,
      secondary,
    ];
    const result = prepareProject(data, primary, { ...catalog, profiles }, engine, "project");
    expect(result.book.filaments?.[1]).toEqual({
      color: colors[1],
      profile_id: secondary.id,
      profile_sha256: secondary.sha256,
    });
    expect(result.notices).not.toContain("import_materials");
  });
  it("flags ambiguous secondary presets in legacy catalogs", () => {
    const data = imported();
    data.manifest.filaments[1].name = "PLA Silk";
    const choices = ["smooth", "textured"].map((id) => ({ ...profile, id, filament: "PLA Silk" }));
    const profiles = [profile, ...choices];
    const result = prepareProject(data, profile, { ...catalog, profiles }, engine, "project");
    expect(result.book.filaments?.[1]).toEqual({
      color: colors[1],
      profile_id: profile.id,
      profile_sha256: profile.sha256,
    });
    expect(result.notices).toContain("import_materials");
  });
  it("keeps a supported first layer beside an unavailable support selector", () => {
    const data = imported();
    data.manifest.filaments = [];
    data.manifest.plates = data.manifest.plates.slice(0, 1);
    data.pieces = data.pieces.slice(0, 1);
    data.pieces[0].items[0].pose = origin;
    data.manifest.settings = {
      expert: { initial_layer_print_height: 0.24, support_filament: 0 },
    };
    const single = { ...sliceProfile, expert_defaults: { initial_layer_print_height: 0.2 } };
    const result = prepareProject(
      data,
      single,
      { ...catalog, profiles: [single] },
      sliceEngine,
      "project",
    );
    expect(result.incompatible).toBe(false);
    expect(snapshot(result.book).settings.expert).toEqual({ initial_layer_print_height: 0.24 });
    expect(result.notices).toContain("import_settings");
  });
  it("keeps independent plate overrides when a fan range conflicts", () => {
    const data = imported();
    const defaults = { fan_min_speed: 20, fan_max_speed: 60, top_surface_speed: 100 };
    data.manifest.settings.expert = { fan_min_speed: 30, fan_max_speed: 50 };
    data.manifest.plates[1].settings.expert = { fan_min_speed: 55, top_surface_speed: 130 };
    const result = prepareProject(
      data,
      { ...profile, expert_defaults: defaults },
      catalog,
      engine,
      "project",
    );
    expect(snapshot(result.book).other_plates[0].settings.expert).toEqual({
      fan_min_speed: 30,
      fan_max_speed: 50,
      top_surface_speed: 130,
    });
    expect(result.notices).toContain("import_settings");
  });
  it("keeps a valid paired fan range beside an invalid acceleration", () => {
    const data = imported();
    const defaults = { fan_min_speed: 20, fan_max_speed: 60, outer_wall_acceleration: 500 };
    data.manifest.settings.expert = {
      fan_min_speed: 70,
      fan_max_speed: 85,
      outer_wall_acceleration: 30000,
    };
    const result = prepareProject(
      data,
      { ...profile, expert_defaults: defaults },
      catalog,
      engine,
      "project",
    );
    expect(snapshot(result.book).settings.expert).toEqual({ fan_min_speed: 70, fan_max_speed: 85 });
    expect(result.notices).toContain("import_settings");
  });
  it("uses a declared secondary material to guide an untyped first slot", () => {
    const { manifest } = imported();
    manifest.filaments[0].material = null;
    manifest.filaments[1].material = "PETG";
    const petg = { ...profile, id: "petg", material: "PETG", filament: "PETG Black" };
    expect(chooseImportProfile(manifest, [profile, petg])).toBe(petg);
  });
});
