/**
 * A multipart set refers to Models and owns none of them. The observer must name every way in
 * which one is lost, mixed with another or shown to somebody who may not see it.
 */
import { describe, expect, it } from "vitest";
import {
  adopt,
  compareAccess,
  compareShown,
  compareStored,
  goneFrom,
  seenIn,
  type Stored,
  type StoredModel,
  type StoredPerson,
  type StoredSet,
} from "../e2e-real/observer/judge";
import { factsOf } from "../e2e-real/observer/page-facts";
import { storedFor, worldFor } from "../e2e-real/observer/people";
import type { Composition, SetIntent } from "../e2e-real/observer/sets";
import { apply, Impossible, type World } from "../e2e-real/observer/world";

const model = (id: number, name: string, collection: string | null = null): StoredModel => ({
  id,
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
  files: [],
  gcodes: 0,
  fileIds: [],
  fans: [],
});
const lamp = (changes: Partial<StoredSet> = {}): StoredSet => ({
  id: 7,
  name: "lamp",
  description: "Glue it",
  tags: ["petg"],
  collection: "Parts",
  favorite: false,
  fans: [],
  cover: null,
  parts: [
    { name: "base", quantity: 1, choices: [1] },
    { name: "arm", quantity: 2, choices: [2, 3] },
  ],
  ...changes,
});
const ROBIN: StoredPerson = {
  name: "robin",
  grants: [{ collection: "Parts", role: "view", deep: true }],
  models: [{ id: 1, name: "anvil", role: "view" }],
  favorites: [],
  trash: [],
  collections: [{ id: 1, name: "Parts", role: "view" }],
  trashedCollections: [],
  documents: [],
  documentTrash: [],
  sets: [{ id: 7, name: "lamp", role: "view", starred: false }],
  setTrash: [],
  closedSets: [],
  views: [],
  reached: [],
};
const installation = (changes: Partial<Stored> = {}): Stored => ({
  models: [model(1, "anvil", "Parts"), model(2, "bolt"), model(3, "clamp"), model(4, "hook")],
  trash: [],
  collections: [{ id: 1, path: "Parts", address: "parts" }],
  trashedCollections: [],
  sets: [lamp(), lamp({ id: 8, name: "shelf", collection: null })],
  setTrash: [],
  people: [ROBIN],
  ...changes,
});
const EMPTY: World = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};
const known = (stored = installation()): World => adopt(EMPTY, stored);
const after = (...intents: Parameters<typeof apply>[1][]): World => intents.reduce(apply, known());
const setIn = ({ sets = [] }: World, name = "lamp") => sets.find((one) => one.name === name);
const compose = (change: Composition): SetIntent => ({ do: "compose-set", set: "lamp", change });

describe("the parts of a set", () => {
  it.each<{ what: string; change: Composition; parts: string[] }>([
    {
      what: "gain a part",
      change: { add: "hook", to: null, name: "foot" },
      parts: ["1 base 1", "2 arm 2,3", "1 foot 4"],
    },
    {
      what: "gain a variant",
      change: { add: "hook", to: "base" },
      parts: ["1 base 1,4", "2 arm 2,3"],
    },
    { what: "lose a part", change: { remove: "base" }, parts: ["2 arm 2,3"] },
    { what: "change places", change: { raise: "arm" }, parts: ["2 arm 2,3", "1 base 1"] },
    {
      what: "are needed more often",
      change: { count: "base", quantity: 4 },
      parts: ["4 base 1", "2 arm 2,3"],
    },
  ])("$what", ({ change, parts }) => {
    const now = setIn(after(compose(change)))?.parts;
    expect(
      now?.map(({ name, quantity, choices }) => `${quantity} ${name} ${choices.join()}`),
    ).toEqual(parts);
  });
  it.each<{ what: string; change: Composition }>([
    { what: "take a Model twice", change: { add: "anvil", to: "arm" } },
    { what: "take a Model that is not there", change: { add: "ghost", to: "arm" } },
    { what: "lose a part they do not have", change: { remove: "foot" } },
    { what: "raise the first", change: { raise: "base" } },
  ])("cannot $what", ({ change }) => {
    expect(() => after(compose(change))).toThrow(Impossible);
  });
  it("lose a Model with its empty part only when it is deleted for good", () => {
    const trashed = after({ do: "delete", models: ["anvil"] });
    expect(setIn(trashed)?.parts).toHaveLength(2);
    expect(setIn(apply(trashed, { do: "purge", models: ["anvil"] }))?.parts).toMatchObject([
      { name: "arm" },
    ]);
  });
});

describe("a set", () => {
  it("follows its collection without a tag that was deleted", () => {
    const world = after(
      { do: "rename-collection", collection: "Parts", to: "Pieces" },
      { do: "delete-tag", tag: "petg" },
    );
    expect(setIn(world)).toMatchObject({ collection: "Pieces", tags: [] });
  });
  it("comes out of Trash as it went", () => {
    const trashed = after({ do: "trash-set", set: "lamp" });
    expect(setIn(trashed)).toBeUndefined();
    expect(setIn(apply(trashed, { do: "restore-set", set: "lamp" }))).toEqual(setIn(known()));
    expect(apply(trashed, { do: "purge-set", set: "lamp" }).trashedSets).toEqual([]);
  });
  it("is a favorite of whoever says so", () => {
    const star = { do: "edit-set", set: "lamp", to: { favorite: true } } as const;
    expect(setIn(after(star))).toMatchObject({ favorite: true, fans: [] });
    const robins = apply({ ...known(), person: "robin" }, star);
    expect(setIn(robins)).toMatchObject({ favorite: false, fans: ["robin"] });
    expect(setIn(worldFor(robins))).toMatchObject({ favorite: true });
  });
});

describe("the store", () => {
  const wrong = (world: World, changes: Partial<Stored> = {}) =>
    compareStored(world, installation(changes)).map(({ kind, subject }) => `${kind}: ${subject}`);
  const shelf = lamp({ id: 8, name: "shelf", collection: null });

  it("is right when it holds what was asked", () => {
    expect(wrong(known())).toEqual([]);
    const world = after(
      {
        do: "add-set",
        set: "kit",
        collection: null,
        description: "Glue it",
        models: ["anvil", "bolt"],
      },
      { do: "tag-set", set: "kit", tag: "petg" },
    );
    const kit = lamp({
      id: 9,
      name: "kit",
      collection: null,
      parts: [
        { name: "anvil", quantity: 1, choices: [1] },
        { name: "bolt", quantity: 1, choices: [2] },
      ],
    });
    expect(wrong(world, { sets: [lamp(), shelf, kit] })).toEqual([]);
  });
  it.each<{ what: string; found: Partial<StoredSet>; field: string }>([
    { what: "a name", found: { name: "lamps" }, field: "name" },
    { what: "a description", found: { description: "" }, field: "description" },
    { what: "a tag", found: { tags: [] }, field: "tags" },
    { what: "its collection", found: { collection: null }, field: "collection" },
    { what: "a star", found: { favorite: true }, field: "favorite" },
    { what: "a cover", found: { cover: "abc" }, field: "cover" },
    {
      what: "a variant",
      found: {
        parts: [
          { name: "base", quantity: 1, choices: [1] },
          { name: "arm", quantity: 2, choices: [2] },
        ],
      },
      field: "parts",
    },
    {
      what: "how many of a part it needs",
      found: { parts: [{ ...lamp().parts[0], quantity: 2 }, lamp().parts[1]] },
      field: "parts",
    },
    { what: "the order", found: { parts: lamp().parts.toReversed() }, field: "parts" },
  ])("may not change $what", ({ found, field }) => {
    expect(wrong(known(), { sets: [lamp(found), shelf] })).toEqual([
      `field-changed: ${field} of multipart set lamp`,
    ]);
  });
  it.each<{ what: string; world: World; changes: Partial<Stored>; found: string[] }>([
    {
      what: "loses one",
      world: known(),
      changes: { sets: [shelf] },
      found: ["missing: multipart set lamp"],
    },
    {
      what: "makes one twice",
      world: known(),
      changes: { sets: [lamp(), lamp({ id: 9 }), shelf] },
      found: ["duplicated: multipart set lamp"],
    },
    {
      what: "brings one back",
      world: after({ do: "trash-set", set: "lamp" }),
      changes: {},
      found: ["returned: multipart set lamp"],
    },
    {
      what: "loses one in Trash",
      world: after({ do: "trash-set", set: "lamp" }),
      changes: { sets: [shelf] },
      found: ["missing: multipart set lamp"],
    },
    {
      what: "loses one in Trash whose name another has",
      world: known(installation({ setTrash: [{ id: 9, name: "lamp", collection: "Parts" }] })),
      changes: {},
      found: ["missing: multipart set lamp"],
    },
    {
      what: "has one in the Library and in Trash",
      world: known(),
      changes: { setTrash: [{ id: 7, name: "lamp", collection: "Parts" }] },
      found: ["unexpected: multipart set lamp"],
    },
    {
      what: "forgets where one in Trash was",
      world: after({ do: "trash-set", set: "lamp" }),
      changes: { sets: [shelf], setTrash: [{ id: 7, name: "lamp", collection: null }] },
      found: ["field-changed: collection of deleted multipart set lamp"],
    },
    {
      what: "puts another in its place",
      world: known(),
      changes: { sets: [lamp({ id: 9 }), shelf] },
      found: ["missing: multipart set lamp", "unexpected: multipart set lamp"],
    },
    {
      what: "keeps one that was deleted for good",
      world: after({ do: "trash-set", set: "lamp" }, { do: "purge-set", set: "lamp" }),
      changes: { sets: [shelf], setTrash: [{ id: 7, name: "lamp", collection: "Parts" }] },
      found: ["unexpected: multipart set lamp"],
    },
  ])("is reported when it $what", ({ world, changes, found }) => {
    expect(wrong(world, changes)).toEqual(found);
  });
  it("may not mean another Model that has the same name", () => {
    const twins = [
      model(1, "anvil", "Parts"),
      ...["bolt", "clamp", "clamp"].map((name, at) => model(at + 2, name)),
    ];
    const swapped = [lamp().parts[0], { ...lamp().parts[1], choices: [2, 4] }];
    const world = known(installation({ models: twins }));
    expect(wrong(world, { models: twins })).toEqual([]);
    expect(wrong(world, { models: twins, sets: [lamp({ parts: swapped }), shelf] })).toEqual([
      "field-changed: parts of multipart set lamp",
    ]);
  });
  it("is lost when the public API lists none any more", () => {
    const { sets: _sets, ...without } = installation();
    expect(compareStored(known(), without).map(({ subject }) => subject)).toEqual(
      expect.arrayContaining(["multipart set lamp", "multipart set shelf"]),
    );
  });
  it("must keep the picture that it once made of a new cover", () => {
    const covered = after({ do: "edit-set", set: "lamp", to: { cover: "new" } });
    const pictured = { sets: [lamp({ cover: "one" }), shelf] };
    expect(wrong(covered, pictured)).toEqual([]);
    expect(wrong(covered)).toEqual(["field-changed: cover of multipart set lamp"]);
    const now = adopt(covered, installation(pictured));
    expect(wrong(now, { sets: [lamp({ cover: "other" }), shelf] })).toEqual([
      "field-changed: cover of multipart set lamp",
    ]);
  });
  it("tells what a set in Trash held, once it is back", () => {
    const setTrash = [{ id: 7, name: "lamp", collection: "Parts" }];
    const trashed = installation({ sets: [shelf], setTrash });
    const now = adopt(after({ do: "trash-set", set: "lamp" }), trashed);
    const back = apply(now, { do: "restore-set", set: "lamp" });
    expect(wrong(back)).toEqual([]);
    expect(wrong(back, { sets: [lamp({ parts: [] }), shelf] })).toEqual([
      "field-changed: parts of multipart set lamp",
    ]);
  });
});

describe("a person", () => {
  it.each<{ what: string; sets: StoredPerson["sets"]; found: string[] }>([
    { what: "all of theirs", sets: ROBIN.sets, found: [] },
    { what: "none", sets: [], found: ["withheld multipart set lamp to robin"] },
    {
      what: "one of others",
      sets: [...(ROBIN.sets ?? []), { id: 8, name: "shelf", role: "view", starred: false }],
      found: ["exposed multipart set shelf to robin"],
    },
  ])("is given $what", ({ sets, found }) => {
    const stored = installation({ people: [{ ...ROBIN, sets }] });
    expect(compareAccess(stored).map(({ kind, subject }) => `${kind} ${subject}`)).toEqual(found);
  });
  it("sees which sets they starred", () => {
    const sets = [{ id: 7, name: "lamp", role: "view" as const, starred: true }];
    expect(compareStored(known(), installation({ people: [{ ...ROBIN, sets }] }))).toMatchObject([
      { subject: "favorite multipart sets of robin", expected: "nothing", found: "lamp" },
    ]);
  });
  it("sees the sets of their collections", () => {
    expect(storedFor(installation(), "robin").sets?.map(({ name }) => name)).toEqual(["lamp"]);
    expect(worldFor({ ...known(), person: "robin" }).sets?.map(({ name }) => name)).toEqual([
      "lamp",
    ]);
  });
});

const page = ({
  title = "lamp",
  quantity = 2,
  arm = `
        - link "bolt 1 source file · 0 G-code revisions"
        - link "clamp 1 source file · 0 G-code revisions"`,
  edit = `
      - button "Edit multipart set"`,
} = {}) => `
- main:
  - heading "${title}" [level=1]
  - region "Set details":
    - term: Parts
    - definition: "2"
  - region "Pieces to print":
      - heading "Pieces to print" [level=2]${edit}
      - region "base":
        - text: "1"
        - heading "base" [level=3]
        - text: × 1 per object
        - link "anvil 1 source file · 1 G-code revision"
      - region "arm":
        - text: "2"
        - heading "arm" [level=3]
        - text: × ${quantity} per object${arm}
  - term: Collection
  - definition: Parts
  - term: Tags
  - definition: petg
`;

describe("the page of a set", () => {
  const wrong = (snapshot: string, stored = installation()) =>
    compareShown(factsOf("/multipart-models/7", snapshot), stored).map(({ subject }) => subject);

  it("agrees when it shows what is stored", () => {
    expect(wrong(page())).toEqual([]);
  });
  it.each([
    { fact: "set name", snapshot: page({ title: "lamps" }) },
    { fact: "parts", snapshot: page({ quantity: 1 }) },
    { fact: "parts", snapshot: page({ arm: "" }) },
    { fact: "rights", snapshot: page({ edit: "" }) },
  ])("disagrees about its $fact", ({ fact, snapshot }) => {
    expect(wrong(snapshot)).toEqual([`${fact} at /multipart-models/7`]);
  });
  it("shows nothing of a Model that its reader may not see", () => {
    const robins = storedFor(installation(), "robin");
    const redacted = `
        - text: Model unavailable 0 source files · 0 G-code revisions
        - text: Model unavailable 0 source files · 0 G-code revisions`;
    expect(wrong(page({ arm: redacted, edit: "" }), robins)).toEqual([]);
    expect(wrong(page({ edit: "" }), robins)).toEqual(["parts at /multipart-models/7"]);
  });
  it("is not read while it is edited", () => {
    const editor = '- main:\n  - heading "lamp" [level=1]\n  - button "Save changes"';
    expect(factsOf("/multipart-models/7", editor)).toMatchObject({ facts: [], absent: [] });
  });
  it("must show the set", () => {
    expect(factsOf("/multipart-models/7", "- main:")).toMatchObject({
      absent: ["set name", "parts"],
    });
  });
});

describe("the Library", () => {
  const cards = (...names: string[]) => `
- main:
  - radio "All ${names.length}"
${names.map((name) => `  - article:\n    - checkbox "Select ${name}"`).join("\n")}
`;
  const wrong = (snapshot: string) =>
    compareShown(factsOf("/?c=parts", snapshot), installation()).map(({ subject }) => subject);

  it("lists sets beside Models", () => {
    expect(wrong(cards("anvil", "lamp"))).toEqual([]);
    expect(wrong(cards("anvil"))).toEqual(["cards at /?c=parts", "total at /?c=parts"]);
  });
  it("knows that a set was there", () => {
    const seen = seenIn(installation());
    expect(goneFrom(seen, installation({ sets: [] })).get("multipart-models/7")).toBe("lamp");
  });
});
