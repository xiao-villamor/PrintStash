/** An operator reads what the printer reports for each filament, never a guess about it. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { loadedFilament } from "@/features/printers/loaded-filament";
import { aMaterialSlot } from "@/test-support/factories";
import type { MaterialSlotRead } from "@/types";

const petg = { toolIndex: 0, materialType: "PETG", colorHex: "#000000" };

const slot = (position: string, over: Partial<MaterialSlotRead> = {}) =>
  aMaterialSlot({ slot_key: `ams:0:${position}`, source: "bambu_ams", ...over });
const blackPetg = slot("A", { material_type: "PETG", color_hex: "#000000" });
const whitePetg = slot("B", { material_type: "PETG", color_hex: "#FFFFFF" });
const pla = slot("C", { material_type: "PLA", color_hex: "#000000" });
const empty = slot("D", { state: "empty" });
const unknown = slot("D", { state: "unknown" });

describe("loadedFilament", () => {
  it("finds the needed color beside another one", () => {
    expect(loadedFilament(petg, [whitePetg, blackPetg, pla])).toBe("reported");
  });

  it("flags a material loaded in another color", () => {
    expect(loadedFilament(petg, [whitePetg, pla])).toBe("other-color");
  });

  it.each([
    ["the slot reports no color", petg, slot("A", { material_type: "PETG" })],
    ["the print declares no color", { ...petg, colorHex: null }, whitePetg],
  ])("claims no color difference when %s", (_case, need, loaded) => {
    expect(loadedFilament(need, [loaded])).toBe("reported");
  });

  it("ignores case or outer spaces when matching", () => {
    const loaded = slot("A", { material_type: " petg ", color_hex: "#abcdef" });
    expect(loadedFilament({ ...petg, colorHex: "#ABCDEF" }, [loaded])).toBe("reported");
  });

  it.each([
    ["another material", [pla]],
    ["another material beside an empty slot", [pla, empty]],
    ["another material beside an unknown slot", [pla, unknown]],
    ["another material beside a spool of unknown material", [pla, slot("A")]],
    ["only empty slots", [empty]],
  ])("reports the material missing with %s", (_case, slots) => {
    expect(loadedFilament(petg, slots)).toBe("missing");
  });

  it.each([
    ["spools without a material", [slot("A"), empty]],
    ["only unknown slots", [unknown]],
    ["the needed material in a stale report", [{ ...blackPetg, stale: true }]],
    ["an empty slot in a stale report", [{ ...empty, stale: true }]],
  ])("stays unconfirmed with %s", (_case, slots) => {
    expect(loadedFilament(petg, slots)).toBe("unconfirmed");
  });

  it("takes a person's word for a slot", () => {
    expect(loadedFilament(petg, [{ ...blackPetg, source: "manual" }])).toBe("reported");
  });

  describe.each([
    "creality_cfs",
    "qidi_box",
    "snapmaker_u1",
    "happy_hare",
    "moonraker_lanes",
    "flashforge_station",
    "elegoo_canvas",
  ] satisfies MaterialSlotRead["source"][])("with a %s station", (source) => {
    it.each([
      ["the needed material", blackPetg],
      ["another material", pla],
      ["an empty slot", empty],
    ])("stays unconfirmed with %s", (_case, held) => {
      expect(loadedFilament(petg, [{ ...held, source }])).toBe("unconfirmed");
    });
  });

  it("finds a person's spool beside a station", () => {
    const station = { ...pla, source: "creality_cfs" as const };
    expect(loadedFilament(petg, [station, { ...blackPetg, source: "manual" }])).toBe("reported");
  });

  it("does not call a filament missing while a station may hold it", () => {
    const station = { ...blackPetg, source: "snapmaker_u1" as const };
    expect(loadedFilament(petg, [station, { ...empty, source: "manual" }])).toBe("unconfirmed");
  });

  describe("on a printer with several fed tools", () => {
    const left = slot("A", { material_type: "PETG", color_hex: "#000000", tool_key: "tool0" });
    const right = slot("B", { material_type: "PLA", color_hex: "#000000", tool_key: "tool1" });

    it("reads only the filament's own tool", () => {
      expect(loadedFilament({ ...petg, toolIndex: 1 }, [left, right])).toBe("missing");
    });

    it("stays unconfirmed for a tool without a feed", () => {
      expect(loadedFilament({ ...petg, toolIndex: 2 }, [left, right])).toBe("unconfirmed");
    });
  });

  it.each([
    ["the printer has no slots", petg, []],
    [
      "the only record is an active-spool reference",
      petg,
      [aMaterialSlot({ source: "moonraker_spoolman", external_spool_id: 7, state: "unknown" })],
    ],
    ["the print declares no material", { ...petg, materialType: null }, [blackPetg]],
    ["the declared material is blank", { ...petg, materialType: " " }, [blackPetg]],
  ])("compares nothing when %s", (_case, need, slots) => {
    expect(loadedFilament(need, slots)).toBeNull();
  });
});
