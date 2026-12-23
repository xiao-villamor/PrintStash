/** The observer's own model of the user's Library. If it is wrong, every verdict is. */
import { describe, expect, it } from "vitest";
import {
  advance,
  apply,
  Impossible,
  results,
  type Details,
  type Intent,
  type World,
} from "../e2e-real/observer/world";

const file = (sha256: string) => ({ name: `${sha256}.stl`, sha256 });
const details = (name: string, collection: string | null = null): Details => ({
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
});
const add = (name: string, collection: string | null = null, sha256 = name): Intent => ({
  do: "add-model",
  details: details(name, collection),
  files: [file(sha256)],
});
const empty: World = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};
const after = (...intents: Intent[]) => intents.reduce(apply, empty);
const create = (collection: string): Intent => ({ do: "create-collection", collection });
const places = ({ models }: World) => models.map(({ name, collection }) => [name, collection]);
const parts = [create("Parts"), create("Parts/Small"), create("Partsy")];

describe("world", () => {
  it("renames a collection with everything inside it", () => {
    const world = after(...parts, add("gear", "Parts/Small"), add("cap", "Partsy"), {
      do: "rename-collection",
      collection: "Parts",
      to: "Spares",
    });
    expect(world.collections).toEqual(["Spares", "Spares/Small", "Partsy"]);
    expect(places(world)).toEqual([
      ["gear", "Spares/Small"],
      ["cap", "Partsy"],
    ]);
  });
  it("detaches the Models of a deleted collection", () => {
    const deleted = after(...parts, add("gear", "Parts/Small"), add("cap", "Partsy"), {
      do: "delete-collection",
      collection: "Parts",
    });
    expect(deleted.collections).toEqual(["Partsy"]);
    expect(places(deleted)).toEqual([["cap", "Partsy"]]);

    const restored = apply(deleted, { do: "restore-collection", collection: "Parts" });
    expect(restored.collections).toEqual(["Partsy", "Parts", "Parts/Small"]);
    expect(restored.trash.map(({ name }) => name)).toEqual(["gear"]);

    const returned = apply(restored, { do: "restore", models: ["gear"] });
    expect(places(returned)).toContainEqual(["gear", null]);
  });
  it("restores only the subfolders deleted in the same action", () => {
    const world = after(
      ...parts,
      { do: "delete-collection", collection: "Parts/Small" },
      { do: "delete-collection", collection: "Parts" },
      { do: "restore-collection", collection: "Parts" },
    );
    expect(world.collections).toEqual(["Partsy", "Parts"]);
  });
  it("returns a deleted Model to its collection", () => {
    const world = after(
      ...parts,
      add("gear", "Parts"),
      { do: "delete", models: ["gear"] },
      { do: "restore", models: ["gear"] },
    );
    expect(places(world)).toEqual([["gear", "Parts"]]);
  });
  it("keeps one Model for the same bytes", () => {
    const again = add("copy", null, "gear");
    expect(places(after(add("gear"), again))).toEqual([["gear", null]]);
    expect(places(after(add("gear"), { do: "delete", models: ["gear"] }, again))).toEqual([
      ["gear", null],
    ]);
  });
  it("allows a deliberate second upload to add a file, never a Model", () => {
    const worlds = results(after(add("gear")), add("copy", null, "gear"));
    expect(worlds.map(places)).toEqual([[["gear", null]], [["gear", null]]]);
    expect(worlds.map(({ models }) => models[0].files.length)).toEqual([1, 2]);
    expect(results(after(add("gear")), add("cap"))).toHaveLength(1);
  });
  it.each([
    { from: null, to: "Parts", at: "Parts" },
    { from: "Parts", to: "Other", at: "Parts" },
    { from: "Parts", to: null, at: "Parts" },
  ])("keeps a Model uploaded again at $at from $from to $to", ({ from, to, at }) => {
    const held = after(create("Parts"), create("Other"), add("gear", from));
    const filed = (world: World) =>
      results(world, add("again", to, "gear")).map(({ models }) =>
        models.map((one) => one.collection),
      );
    expect(filed(held)).toEqual([[at], [at]]);
    expect(filed(apply(held, { do: "delete", models: ["gear"] }))).toEqual([[at], [at]]);
  });
  it("moves only the Model that is known by the bytes uploaded again", () => {
    const gcode = { name: "gear.gcode", sha256: "sliced" };
    const sliced: Intent = { do: "add-model", details: details("sliced"), files: [gcode] };
    const pair: Intent = { ...sliced, details: details("gear"), files: [file("gear"), gcode] };
    const [, , both] = results(after(create("Parts"), pair), sliced);
    const [filed] = results(both, { ...sliced, details: details("again", "Parts") });
    expect(places(filed)).toEqual([
      ["gear", null],
      ["sliced", "Parts"],
    ]);
  });
  it("lets one of two Models with the same G-code gain a copy of it", () => {
    const sliced = add("sliced", null, "gear");
    const [meshed] = apply(empty, add("gear", null)).models;
    const mesh = { name: "gear.stl", sha256: "mesh" };
    const both: World = {
      ...empty,
      models: [
        { ...meshed, name: "meshed", files: [...meshed.files, mesh] },
        { ...meshed, name: "sliced" },
      ],
    };
    const counts = results(both, sliced).map(({ models }) =>
      models.map(({ files }) => files.length),
    );
    expect(counts).toEqual([
      [2, 1],
      [3, 1],
      [2, 2],
      [3, 2],
    ]);
  });
  it("allows G-code of a Model with a mesh to begin a Model of its own", () => {
    const gcode = { name: "gear.gcode", sha256: "sliced" };
    const sliced: Intent = { do: "add-model", details: details("copy"), files: [gcode] };
    const pair: Intent = {
      do: "add-model",
      details: details("gear"),
      files: [file("gear"), gcode],
    };
    const counts = (first: Intent) =>
      results(after(first), sliced).map(({ models }) => models.length);
    expect(counts(pair)).toEqual([1, 1, 2]);
    expect(counts({ ...pair, files: [gcode] })).toEqual([1, 1]);
  });
  it("edits every chosen Model", () => {
    const world = after(add("a"), add("b"), add("c"), {
      do: "edit",
      models: ["a", "b"],
      set: { tags: ["petg"] },
    });
    expect(world.models.map(({ tags }) => tags)).toEqual([["petg"], ["petg"], []]);
  });
  it("removes one file", () => {
    const world = after(
      add("gear"),
      { do: "add-file", model: "gear", file: file("second") },
      { do: "remove-file", model: "gear", sha256: "gear" },
    );
    expect(world.models[0].files).toEqual([file("second")]);
  });
  it.each<Intent>([
    { do: "edit", models: ["ghost"], set: { favorite: true } },
    { do: "restore", models: ["ghost"] },
    { do: "purge", models: ["ghost"] },
    { do: "delete-collection", collection: "ghost" },
    { do: "restore-collection", collection: "ghost" },
    { do: "remove-file", model: "gear", sha256: "ghost" },
    add("cap", "ghost"),
  ])("refuses to record $do of something that is not there", (intent) => {
    const candidates = [{ world: after(add("gear")), landed: new Set<never>() }];
    expect(() => advance(candidates, { intent }, "done")).toThrow(Impossible);
  });
  it("drops the worlds in which a later action was impossible", () => {
    const start = [{ world: empty, landed: new Set<never>() }];
    const lost = advance(start, { intent: add("gear") }, "lost");
    expect(lost.map(({ world }) => world.models.length)).toEqual([0, 1]);
    const next = advance(lost, { intent: { do: "delete", models: ["gear"] } }, "done");
    expect(next.map(({ world }) => world.trash.map(({ name }) => name))).toEqual([["gear"]]);
  });
});
