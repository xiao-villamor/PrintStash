/*
 * What a reviewed ZIP will create, worked out before anything is written.
 *
 * Pieces of one set need different names, and the server refuses the set when two
 * match after folding case and spaces. Folders become Collections by the same rule
 * the import applies, so the paths shown are the paths that appear.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { archiveDestinations, folderDestinations, suggestedPartNames } from "@/lib/archive-plan";

const suggest = (...entries: string[]) => [...suggestedPartNames(entries).values()];

describe("suggestedPartNames", () => {
  it("uses the file name when it is unique", () => {
    expect(suggest("Left/bracket.stl", "lid.stl")).toEqual(["bracket", "lid"]);
  });

  it("adds the folder to names that repeat", () => {
    expect(suggest("Left/bracket.stl", "Right/bracket.stl")).toEqual([
      "bracket (Left)",
      "bracket (Right)",
    ]);
  });

  it("compares names the way the server does", () => {
    expect(suggest("Left/Bracket.stl", "Right/bracket.stl")).toEqual([
      "Bracket (Left)",
      "bracket (Right)",
    ]);
  });

  it("climbs until the folders differ", () => {
    expect(suggest("A/v1/arm.stl", "B/v1/arm.stl")).toEqual(["arm (A / v1)", "arm (B / v1)"]);
  });

  it("leaves the piece at the root with its plain name", () => {
    expect(suggest("arm.stl", "B/arm.stl")).toEqual(["arm", "arm (B)"]);
  });

  it("falls back to the format inside one folder", () => {
    expect(suggest("A/arm.stl", "A/arm.3mf")).toEqual(["arm (A, stl)", "arm (A, 3mf)"]);
  });
});

const named = (label: string, path = label) => ({ path, label });

describe("archiveDestinations", () => {
  const plan = (parent: string, archiveName: string, models: string[], folders: string[] = []) =>
    archiveDestinations({
      parent: named(parent),
      archiveName,
      models,
      documents: 0,
      archiveFolders: new Set(folders),
    });

  it("nests the folders of the ZIP under its own", () => {
    expect(plan("Workshop", "Doors.zip", ["Left/hinge.stl", "Left/pin.stl", "lid.stl"])).toEqual([
      { path: "Workshop/Doors", count: 1 },
      { path: "Workshop/Doors/Left", count: 2 },
    ]);
  });

  it.each([
    { label: "the ZIP", parent: "", archive: "Doors.zip", entry: "doors/lid.stl", path: "Doors" },
    { label: "the parent", parent: "Doors", archive: "doors.zip", entry: "lid.stl", path: "Doors" },
  ])("does not repeat the name of $label", ({ parent, archive, entry, path }) => {
    expect(plan(parent, archive, [entry])).toEqual([{ path, count: 1 }]);
  });

  it("names an opened inner archive without its suffix", () => {
    expect(plan("", "set.tar.gz", ["arm.rar/v2/arm.stl"], ["arm.rar"])).toEqual([
      { path: "set/arm/v2", count: 1 },
    ]);
  });

  it("files the guides with the ZIP", () => {
    expect(
      archiveDestinations({
        parent: named(""),
        archiveName: "set.zip",
        models: [],
        documents: 2,
        archiveFolders: new Set(),
      }),
    ).toEqual([{ path: "set", count: 2 }]);
  });
});

describe("folderDestinations", () => {
  it("counts the files each Collection gets", () => {
    expect(folderDestinations(named("Doors"), ["", "doors/Left", "doors/Left", "Pins"])).toEqual([
      { path: "Doors", count: 1 },
      { path: "Doors/Left", count: 2 },
      { path: "Doors/Pins", count: 1 },
    ]);
  });

  it.each([
    { label: "Piezas Únicas", path: "piezas-unicas", folder: "Piezas Únicas" },
    { label: "Caja v1.2", path: "caja-v1-2", folder: "Caja v1.2" },
    { label: "Estantería", path: "taller/caja", folder: "Caja" },
  ])("shows $label once for its own folder", ({ label, path, folder }) => {
    expect(folderDestinations(named(label, path), [folder, `${folder}/Left`])).toEqual([
      { path: label, count: 1 },
      { path: `${label}/Left`, count: 1 },
    ]);
  });

  it("shows the folder that the path of the Collection does not repeat", () => {
    expect(folderDestinations(named("Caja", "caja-2"), ["Caja"])).toEqual([
      { path: "Caja/Caja", count: 1 },
    ]);
  });

  it("counts folders that share a Collection once", () => {
    expect(folderDestinations(named(""), ["My Doors", "my doors"])).toEqual([
      { path: "My Doors", count: 2 },
    ]);
  });

  it("keeps apart the folders the server keeps apart", () => {
    expect(folderDestinations(named(""), ["日本", "中国", "v1.2", "v1-2"])).toHaveLength(4);
  });
});
