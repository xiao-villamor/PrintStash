/**
 * A document is known by its identity. The observer must name one that is gone from Trash or in
 * two places at once, also when another has its name, and one that would come back elsewhere.
 */
import { describe, expect, it } from "vitest";
import {
  adopt,
  compareStored,
  type Stored,
  type StoredDocument,
  type StoredModel,
} from "../e2e-real/observer/judge";
import { apply, type Intent, type World } from "../e2e-real/observer/world";

type Buried = NonNullable<Stored["documentTrash"]>[number];

const guide: StoredDocument = {
  id: 1,
  name: "guide",
  holds: "text",
  content: "One",
  collection: "Parts",
  model: null,
};
const gear: StoredModel = {
  id: 5,
  name: "gear",
  description: "",
  tags: [],
  collection: "Parts",
  favorite: false,
  files: [],
  gcodes: 0,
  fileIds: [],
};
const PARTS = [
  { id: 1, path: "Parts", address: "parts" },
  { id: 2, path: "Parts/Small", address: "parts/small" },
];
const buried = (changes: Partial<Buried> = {}): Buried => ({
  id: 1,
  name: "guide",
  collection: "Parts",
  model: null,
  ...changes,
});
const installation = (
  documents: StoredDocument[],
  documentTrash: Buried[] = [],
  collections = PARTS,
): Stored => ({
  models: [gear],
  trash: [],
  collections,
  trashedCollections: [],
  documents,
  documentTrash,
});
const NOTHING: World = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};
const known = (stored: Stored, ...intents: Intent[]): World =>
  intents.reduce(apply, adopt(NOTHING, stored));
const wrong = (world: World, stored: Stored) =>
  compareStored(world, stored).map(({ kind, subject }) => `${kind} ${subject}`);

const toTrash: Intent = { do: "trash-document", at: { collection: "Parts" }, document: "guide" };
const manual: StoredDocument = { ...guide, id: 3, name: "manual", collection: null, model: 5 };

describe("a document in Trash", () => {
  it.each<{ what: string; world: World; stored: Stored; found: string[] }>([
    {
      what: "is there",
      world: known(installation([guide]), toTrash),
      stored: installation([], [buried()]),
      found: [],
    },
    {
      what: "is gone, and another has its name",
      world: known(installation([guide, { ...guide, id: 2 }], [buried({ id: 4 })])),
      stored: installation([guide, { ...guide, id: 2 }]),
      found: ["missing document guide"],
    },
    {
      what: "is another with its name",
      world: known(installation([], [buried()])),
      stored: installation([], [buried({ id: 9 })]),
      found: ["missing document guide", "unexpected document guide"],
    },
    {
      what: "lost its collection",
      world: known(installation([], [buried()])),
      stored: installation([], [buried({ collection: null })]),
      found: ["field-changed collection of deleted document guide"],
    },
    {
      what: "is deleted from its own place, which is deleted too",
      world: known(installation([], [buried({ collection: "Parts/Small" })])),
      stored: installation([], [buried({ collection: null })], PARTS.slice(0, 1)),
      found: ["missing collection Parts/Small"],
    },
    {
      what: "has another name",
      world: known(installation([], [buried()])),
      stored: installation([], [buried({ name: "notes" })]),
      found: ["field-changed name of deleted document guide"],
    },
    {
      what: "is in the Library too",
      world: known(installation([guide])),
      stored: installation([guide], [buried()]),
      found: ["unexpected document guide"],
    },
    {
      what: "came back",
      world: known(installation([], [buried()])),
      stored: installation([guide]),
      found: ["returned document guide"],
    },
    {
      what: "of a Model is gone, and another has its name",
      world: known(installation([manual], [buried({ id: 4, name: "manual", model: 5 })])),
      stored: installation([manual]),
      found: ["missing document manual of gear"],
    },
  ])("$what", ({ world, stored, found }) => {
    expect(wrong(world, stored)).toEqual(found);
  });
  it("comes back with what it held, to the collection where it was", () => {
    const [before, trashed] = [installation([guide]), installation([], [buried()])];
    const world = apply(adopt(known(before, toTrash), trashed), {
      do: "restore-document",
      at: { collection: "Parts" },
      document: "guide",
    });
    expect(wrong(world, before)).toEqual([]);
    expect(wrong(world, installation([{ ...guide, collection: null }]))).toEqual([
      "field-changed collection of document guide",
    ]);
  });
});

describe("a document in the Library", () => {
  it("is not the one that was there, though it has the same name", () => {
    expect(wrong(known(installation([guide])), installation([{ ...guide, id: 2 }]))).toEqual([
      "missing document guide",
      "unexpected document guide",
    ]);
  });
  it("is lost when the public API lists none any more", () => {
    const { documents: _documents, ...without } = installation([]);
    expect(wrong(known(installation([guide, manual])), without)).toEqual([
      "missing document guide",
      "missing document manual of gear",
    ]);
  });
  it("is found by its name while its identity is unknown", () => {
    const { id: _id, collection, model: _model, ...written } = guide;
    const add: Intent = { do: "add-document", at: { collection }, document: written };
    const world = known(installation([]), add);
    expect(wrong(world, installation([guide]))).toEqual([]);
    expect(wrong(world, installation([guide, { ...guide, id: 2 }]))).toEqual([
      "duplicated document guide",
    ]);
  });
});
