/*
 * Parts are compared by name, never by upload order: a part present on one
 * side only stays unpaired, and the versions' primary parts come first.
 */
import { describe, expect, it } from "vitest";
import { aRevision } from "@/test-support/factories";
import type { FileRead } from "@/types";
import { pairVersionParts, partName } from "../geometry-pairing";

function part(id: number, name: string, version: number, over: Partial<FileRead> = {}): FileRead {
  return aRevision({
    id,
    original_filename: name,
    file_type: name.endsWith(".3mf") ? "3mf" : "stl",
    design_version_id: version,
    ...over,
  });
}

describe("partName", () => {
  it.each([
    ["bracket_v2.stl", "bracket"],
    ["Bracket v3.3mf", "bracket"],
    ["bracket-rev4.stl", "bracket"],
    ["bracket (1).stl", "bracket"],
    ["clip_body_v1.2.stl", "clip body"],
    ["gear 24T.stl", "gear 24t"],
  ])("reads %s as the part %s", (filename, expected) => {
    expect(partName(filename)).toBe(expected);
  });
});

describe("pairVersionParts", () => {
  const reference = { id: 1, primary_file_id: 11 };
  const compare = { id: 2, primary_file_id: 22 };

  it("pairs parts by name whatever order they were uploaded in", () => {
    const pairs = pairVersionParts(
      [
        part(11, "clip_body_v1.stl", 1),
        part(12, "clip_latch_v1.stl", 1),
        part(21, "clip_latch_v2.stl", 2),
        part(22, "clip_body_v2.stl", 2),
      ],
      reference,
      compare,
    );
    expect(pairs.map((pair) => [pair.reference?.id, pair.compare?.id])).toEqual([
      [11, 22],
      [12, 21],
    ]);
  });

  it("pairs a single renamed part on each side", () => {
    const pairs = pairVersionParts(
      [part(11, "knob.stl", 1), part(22, "valve_handle.3mf", 2)],
      reference,
      compare,
    );
    expect(pairs.map((pair) => [pair.reference?.id, pair.compare?.id])).toEqual([[11, 22]]);
  });

  it("leaves a part on one side only unpaired", () => {
    const pairs = pairVersionParts(
      [
        part(11, "body.stl", 1),
        part(22, "body.stl", 2),
        part(23, "spacer.stl", 2),
        part(24, "washer.stl", 2),
      ],
      reference,
      compare,
    );
    expect(pairs.map((pair) => [pair.reference?.id ?? null, pair.compare?.id ?? null])).toEqual([
      [11, 22],
      [null, 23],
      [null, 24],
    ]);
  });

  it("ignores sliced files, which have no mesh to compare", () => {
    const pairs = pairVersionParts(
      [
        part(11, "body.stl", 1),
        part(13, "body.gcode", 1, { file_type: "gcode" }),
        part(22, "body.stl", 2),
        part(25, "plate.3mf", 2, { sliced_geometry: "gcode_only" }),
      ],
      reference,
      compare,
    );
    expect(pairs).toHaveLength(1);
  });
});
