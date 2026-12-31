/** The observer's own model of the user's Library. If it is wrong, every verdict is. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  advance,
  apply,
  Impossible,
  results,
  type Action,
  type Details,
  type Intent,
  type Kept,
  type Mark,
  type Model,
  type Outcome,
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
  describe("of what a Model holds", () => {
    const mark = (sha256: string, recommended: boolean): Mark => ({
      sha256,
      label: "",
      status: "",
      notes: "",
      tags: ["spare"],
      recommended,
    });
    const gear: Model = {
      ...details("gear", "Parts"),
      tags: ["spare"],
      id: 1,
      files: [file("one"), file("two")],
      kept: { source: "", marks: [mark("one", true), mark("two", false)], trashedFiles: [] },
    };
    const held: World = { ...empty, models: [gear], collections: ["Parts"] };
    const keptAfter = (...intents: Intent[]) => intents.reduce(apply, held).models[0].kept;
    const recommended = (kept: Kept | undefined) =>
      kept?.marks.map((one) => [one.sha256, one.recommended]);

    it("recommends one file in place of another", () => {
      const set = { recommended: true };
      expect(recommended(keptAfter({ do: "mark", model: "gear", sha256: "two", set }))).toEqual([
        ["one", false],
        ["two", true],
      ]);
    });
    it("labels several files in one write", () => {
      const labels = (outcome: Outcome) => {
        const intent: Intent = {
          do: "label-files",
          model: "gear",
          files: ["one", "two"],
          label: "x",
        };
        const start = { world: held, landed: new Set<Action>() };
        return advance([start], { intent }, outcome).map(({ world }) =>
          world.models[0].kept?.marks.map(({ label }) => label),
        );
      };
      expect(labels("done")).toEqual([["x", "x"]]);
      expect(labels("lost")).toEqual([
        ["", ""],
        ["x", "x"],
      ]);
    });
    it("leaves the choice of another file to the product", () => {
      const remove = (sha256: string): Intent => ({ do: "remove-file", model: "gear", sha256 });
      expect(recommended(keptAfter(remove("one")))).toEqual([["two", null]]);
      expect(recommended(keptAfter(remove("two")))).toEqual([["one", true]]);
    });
    it.each([
      { name: "cut.gcode", recommended: false },
      { name: "cut.gcode.3mf", recommended: false },
      { name: "cut.stl", recommended: false },
    ])("knows that $name is new and needs a test", ({ name, recommended: chosen }) => {
      const kept = keptAfter({ do: "add-file", model: "gear", file: { name, sha256: "cut" } });
      expect(kept?.marks.at(-1)).toEqual({
        ...mark("cut", chosen),
        status: "needs_test",
        tags: [],
      });
    });
    it.each([
      { name: "cap.gcode.3mf", recommended: null },
      { name: "cap.3mf", recommended: false },
    ])(
      "lets the product recommend $name of a new Model if it is sliced",
      ({ name, recommended }) => {
        const files = [{ name, sha256: "cap" }];
        const { models } = apply(held, { do: "add-model", details: details("cap"), files });
        expect(models[1].kept?.marks[0].recommended).toBe(recommended);
      },
    );
    it("returns a file from the trash of its Model with what was noted on it", () => {
      const trashed = apply(held, { do: "trash-file", model: "gear", sha256: "two" });
      expect(trashed.models[0].files).toEqual([file("one")]);
      expect(trashed.models[0].kept?.trashedFiles).toEqual([file("two")]);
      expect(apply(trashed, { do: "restore-file", model: "gear", sha256: "two" })).toEqual(held);
      expect(() => apply(held, { do: "restore-file", model: "gear", sha256: "two" })).toThrow(
        Impossible,
      );
    });
    it("changes nothing else with its source", () => {
      const source = "https://example.com/gear";
      const linked = apply(held, { do: "link-source", model: "gear", source }).models[0];
      expect(linked).toEqual({ ...gear, kept: { ...gear.kept, source } });
    });
    it("takes a deleted tag from everything that has it", () => {
      const about = [{ collection: "Parts", description: "", tags: ["spare", "petg"] }];
      const world = apply(
        { ...held, about, trash: [{ id: 2, name: "cap", contents: gear }] },
        { do: "delete-tag", tag: "spare" },
      );
      expect(JSON.stringify(world)).not.toContain("spare");
      expect(world.about?.[0].tags).toEqual(["petg"]);
    });
    it("adds a tag to those that some Models have", () => {
      const both = { ...held, models: [gear, { ...gear, name: "cap", tags: [] }] };
      const tagged = apply(both, {
        do: "tag",
        models: ["gear", "cap"],
        add: ["petg"],
        remove: ["spare"],
      });
      expect(tagged.models.map(({ tags }) => tags)).toEqual([["petg"], ["petg"]]);
    });
  });
  describe("of what a collection says", () => {
    const about = [
      { collection: "Parts", description: "All parts", tags: ["petg"] },
      { collection: "Parts/Small", description: "", tags: [] },
    ];
    const held: World = { ...after(...parts), about };

    it("follows a collection to its new place", () => {
      const moved = apply(held, { do: "move-collection", collection: "Parts", to: "Partsy" });
      expect(moved.collections).toEqual(["Partsy/Parts", "Partsy/Parts/Small", "Partsy"]);
      expect(moved.about?.map((one) => one.collection)).toEqual([
        "Partsy/Parts",
        "Partsy/Parts/Small",
      ]);
      const back: Intent = { do: "move-collection", collection: "Partsy/Parts", to: null };
      expect(apply(moved, back)).toEqual(held);
    });
    it("does not move a collection into itself", () => {
      const inward: Intent = { do: "move-collection", collection: "Parts", to: "Parts/Small" };
      expect(() => apply(held, inward)).toThrow(Impossible);
    });
    it("comes back with a restored collection", () => {
      const deleted = apply(held, { do: "delete-collection", collection: "Parts" });
      expect(deleted.about).toEqual([]);
      expect(apply(deleted, { do: "purge-collection", collection: "Parts" }).about).toEqual([]);
      const restored = apply(deleted, { do: "restore-collection", collection: "Parts" });
      expect(restored.about).toEqual(about);
    });
    it("changes only what was asked for", () => {
      const set = { description: "Few" };
      const changed = apply(held, { do: "about-collection", collection: "Parts", set });
      expect(changed.about).toEqual([{ ...about[0], ...set }, about[1]]);
    });
  });
  it("holds the saved views by their names", () => {
    const views = (...intents: Intent[]) =>
      intents.reduce(apply, { ...empty, views: ["old"] }).views;
    expect(views({ do: "save-view", view: "new" })).toEqual(["old", "new"]);
    expect(views({ do: "rename-view", view: "old", to: "new" })).toEqual(["new"]);
    expect(views({ do: "delete-view", view: "old" })).toEqual([]);
    expect(() => views({ do: "delete-view", view: "new" })).toThrow(Impossible);
  });
  describe("of an action on several things", () => {
    const [gear, cap] = [add("gear"), add("cap")];
    const both: Intent = {
      do: "all",
      parts: [
        { do: "delete", models: ["gear"] },
        { do: "delete", models: ["cap"] },
      ],
    };
    const start = { world: after(gear, cap), landed: new Set<Action>() };
    const left = (outcome: Outcome) =>
      advance([start], { intent: both }, outcome).map(({ world, landed }) => [
        places(world).map(([name]) => name),
        landed.size,
      ]);

    it("does all of it when it was done", () => {
      expect(left("done")).toEqual([[[], 0]]);
    });
    it("may do a part of it when the answer was lost", () => {
      expect(left("lost")).toEqual([
        [["gear", "cap"], 0],
        [[], 1],
        [["cap"], 0],
        [["gear"], 0],
      ]);
    });
    it("does nothing when it was refused", () => {
      expect(left("refused")).toEqual([[["gear", "cap"], 0]]);
    });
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
