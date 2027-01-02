/** A captured G-code only contributes validated editor values from the same Design Version. */
// @vitest-environment node
import { describe, it, expect } from "vitest";
import { aRevision } from "@/test-support/factories";
import { sliceCatalog, sliceDefaults, sliceFile, sliceProfile } from "@/test-support/slicing";
import type { SliceProfile } from "@/types/slicing";
import type { SlicerProfileRead } from "@/types/slicer-profiles";
import { capturedSettings } from "../captured";

const previous = aRevision({ id: 60, design_version_id: 52, revision_label: "Trial" });
const capture: SlicerProfileRead = {
  file_id: previous.id,
  model_id: 1,
  model_name: "Bracket",
  filename: "old.gcode",
  uploaded_at: "2026-11-02T11:36:01Z",
  printer_model: sliceProfile.machine_model,
  slicer_name: "OrcaSlicer",
  slicer_version: "2.5.3",
  settings: {
    printer: { printer_settings_id: sliceProfile.machine, nozzle_diameter: "0.4" },
    filament: { filament_settings_id: JSON.stringify([sliceProfile.filament]) },
    process: {
      print_settings_id: sliceProfile.process,
      layer_height: "0.16",
      sparse_infill_density: "25%",
      wall_loops: "5",
      enable_support: "1",
      brim_width: "2.5",
      post_process: "untrusted",
    },
  },
};

describe("capturedSettings", () => {
  it("restores safe settings from the source model's previous revisions", () => {
    expect(capturedSettings(sliceFile, [previous], capture, sliceCatalog.profiles)).toEqual({
      profile: sliceProfile,
      name: "Trial",
      settings: {
        ...sliceDefaults,
        layer_height: 0.16,
        sparse_infill_density: 25,
        wall_loops: 5,
        enable_support: true,
        brim_width: 2.5,
      },
    });
  });
  it("declines a captured height outside the live nozzle range", () => {
    const limited: SliceProfile = { ...sliceProfile, layer_heights_mm: [0.2, 0.24] };
    expect(capturedSettings(sliceFile, [previous], capture, [limited])).toBeNull();
  });
  it("matches OrcaSlicer’s quoted single filament preset", () => {
    const settings = {
      ...capture.settings,
      filament: { filament_settings_id: JSON.stringify(sliceProfile.filament) },
    };
    expect(
      capturedSettings(sliceFile, [previous], { ...capture, settings }, sliceCatalog.profiles),
    ).toMatchObject({ name: "Trial", settings: { sparse_infill_density: 25 } });
  });
  it("omits ambiguous profiles for a captured revision", () => {
    const textured = { ...sliceProfile, id: "x1c-textured", sha256: "f".repeat(64) };
    expect(capturedSettings(sliceFile, [previous], capture, [sliceProfile, textured])).toBeNull();
    expect(capturedSettings(sliceFile, [previous], capture, [textured, sliceProfile])).toBeNull();
  });
  it.each([
    { label: "wrong nozzle", printer: { nozzle_diameter: "0.6" } },
    { label: "different plate", printer: { printer_settings_id: "Another machine" } },
    { label: "different material", filament: { filament_settings_id: "Unlisted" } },
    {
      label: "two filaments",
      filament: {
        filament_settings_id: JSON.stringify([sliceProfile.filament, sliceProfile.filament]),
      },
    },
    { label: "out-of-range value", process: { sparse_infill_density: "250%" } },
    { label: "unknown flag", process: { enable_support: "yes" } },
    { label: "missing height", process: { layer_height: "" } },
    { label: "different version", revision: { design_version_id: 100 } },
  ])(
    "omits incompatible revision settings ($label)",
    ({ printer, filament, process, revision }) => {
      const settings = {
        printer: { ...capture.settings.printer, ...printer },
        filament: { ...capture.settings.filament, ...filament },
        process: { ...capture.settings.process, ...process },
      };
      expect(
        capturedSettings(
          sliceFile,
          [{ ...previous, ...revision }],
          { ...capture, settings },
          sliceCatalog.profiles,
        ),
      ).toBeNull();
    },
  );
});
