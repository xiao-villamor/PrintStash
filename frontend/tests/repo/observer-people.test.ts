/**
 * What a person may see and do is judged from what was granted to them. The observer must name
 * what they are shown and may not see, and what they were given and do not get.
 */
import { describe, expect, it } from "vitest";
import {
  adopt,
  compareAccess,
  compareShown,
  compareStored,
  type Stored,
  type StoredModel,
  type StoredPerson,
} from "../e2e-real/observer/judge";
import { allows, roleIn, storedFor, worldFor } from "../e2e-real/observer/people";
import {
  apply,
  Impossible,
  type Grant,
  type Intent,
  type Role,
  type World,
} from "../e2e-real/observer/world";

const model = (id: number, name: string, collection: string | null): StoredModel => ({
  id,
  name,
  description: "",
  tags: [],
  collection,
  favorite: true,
  files: [],
  gcodes: 0,
  fileIds: [],
  fans: [],
});
const EVERYTHING: World = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};
const grant = (collection: string, role: Role = "view", deep = true): Grant => ({
  collection,
  role,
  deep,
});
const ROBIN: StoredPerson = {
  name: "robin",
  grants: [grant("Parts/Small", "edit")],
  models: [{ id: 2, name: "bolt", role: "edit" }],
  favorites: [],
  trash: [{ id: 4, name: "hook" }],
  collections: [{ id: 2, name: "Small", role: "edit" }],
  trashedCollections: [],
  documents: [{ id: 6, name: "guide", role: "edit" }],
  documentTrash: [{ id: 9, name: "note" }],
  setTrash: [{ id: 11, name: "old lamp" }],
  sets: [{ id: 10, name: "lamp", role: "edit", starred: false }],
  closedSets: [],
  views: ["mine"],
  reached: [],
};
const lampIn = (id: number, name: string, collection: string | null) => ({
  id,
  name,
  collection,
  description: "",
  tags: [],
  favorite: false,
  cover: null,
  parts: [],
});

const installation = (person: Partial<StoredPerson> = {}): Stored => ({
  models: [model(1, "anvil", "Parts"), model(2, "bolt", "Parts/Small"), model(3, "clamp", null)],
  trash: [
    { id: 4, name: "hook", collection: "Parts/Small" },
    { id: 5, name: "wedge", collection: "Parts" },
  ],
  collections: [
    { id: 1, path: "Parts", address: "parts" },
    { id: 2, path: "Parts/Small", address: "parts/small" },
  ],
  trashedCollections: ["Old"],
  views: ["ours"],
  documents: [
    { id: 6, name: "guide", holds: "text", content: "One", collection: "Parts/Small", model: null },
    { id: 7, name: "draft", holds: "text", content: "Two", collection: null, model: null },
    { id: 8, name: "manual", holds: "text", content: "Three", collection: null, model: 2 },
    { id: 16, name: "plan", holds: "text", content: "Four", collection: null, model: 1 },
  ],
  documentTrash: [
    { id: 9, name: "note", collection: "Parts/Small", model: null },
    { id: 12, name: "secret", collection: "Parts", model: null },
    { id: 13, name: "sheet", collection: "Parts", model: 1 },
  ],
  sets: [lampIn(10, "lamp", "Parts/Small"), lampIn(14, "vice", "Parts")],
  setTrash: [
    { id: 11, name: "old lamp", collection: "Parts/Small" },
    { id: 15, name: "old vice", collection: "Parts" },
  ],
  people: [{ ...ROBIN, ...person }],
});
const known = (stored = installation()): World => adopt(EVERYTHING, stored);

describe("a role", () => {
  it.each<{ grants: Grant[]; collection: string | null; role: Role | null }>([
    { grants: [grant("Parts")], collection: "Parts/Small", role: "view" },
    { grants: [grant("Parts", "admin", false)], collection: "Parts/Small", role: null },
    { grants: [grant("Parts", "admin", false)], collection: "Parts", role: "admin" },
    { grants: [grant("Parts/Small")], collection: "Parts", role: null },
    { grants: [grant("Part")], collection: "Parts", role: null },
    {
      grants: [grant("Parts", "edit"), grant("Parts/Small")],
      collection: "Parts/Small",
      role: "edit",
    },
    {
      grants: [grant("Parts"), grant("Parts/Small", "edit")],
      collection: "Parts/Small",
      role: "edit",
    },
    { grants: [grant("Parts", "admin")], collection: null, role: null },
  ])("in $collection is $role by $grants", ({ grants, collection, role }) => {
    expect(roleIn(grants, collection)).toBe(role);
  });
  it("is enough for what needs less", () => {
    expect([allows("admin", "edit"), allows("edit", "edit"), allows("view", "edit")]).toEqual([
      true,
      true,
      false,
    ]);
    expect(allows(null, "view")).toBe(false);
  });
});

describe("what a person sees", () => {
  it("is all of it for an administrator", () => {
    const stored = installation();
    expect(storedFor(stored, null)).toBe(stored);
    expect(worldFor(known())).toEqual(known());
  });
  it("is only what is in their collections, from the first that they may see", () => {
    const { models, collections, documents, trashedCollections, views } = storedFor(
      installation(),
      "robin",
    );
    expect(models).toMatchObject([{ name: "bolt", collection: "Small", favorite: false }]);
    expect(collections).toMatchObject([{ path: "Small", role: "edit" }]);
    expect(documents?.map(({ name }) => name)).toEqual(["guide", "manual"]);
    expect({ trashedCollections, views }).toEqual({ trashedCollections: [], views: ["mine"] });
  });
  it("is nothing of the printers, which nobody lets them use", () => {
    const workshop = { machines: [], prints: [] };
    const world = { ...known(), workshop };
    expect(storedFor({ ...installation(), workshop }, "robin").workshop).toBeUndefined();
    expect(worldFor({ ...world, person: "robin" }).workshop).toBeUndefined();
    expect(worldFor(world).workshop).toEqual(workshop);
  });
  it.each<{ person: string | null; address: string; wrong: string[] }>([
    { person: "robin", address: "/printers", wrong: [] },
    { person: "robin", address: "/printers/1", wrong: [] },
    { person: "robin", address: "/printers?tab=queue", wrong: [] },
    { person: "robin", address: "/", wrong: ["page-incomplete"] },
    { person: null, address: "/printers", wrong: ["page-incomplete"] },
  ])("is judged on $address for $person: $wrong", ({ person, address, wrong }) => {
    const shown = { address, facts: [], absent: ["printers"], alerts: [], deep: false };
    const found = compareShown(shown, storedFor(installation(), person));
    expect(found.map(({ kind }) => kind)).toEqual(wrong);
  });
  it("is a collection by its whole path only if they see all of it", () => {
    const seen = (...grants: Grant[]) =>
      worldFor({ ...known(installation({ grants })), person: "robin" }).collections;
    expect(seen(grant("Parts/Small", "edit"))).toEqual([]);
    expect(seen(grant("Parts/Small"), grant("Parts", "view", false))).toEqual([
      "Parts",
      "Parts/Small",
    ]);
  });
  it("is no multipart set of another collection", () => {
    const [stored, world] = [installation(), { ...known(), person: "robin" }];
    expect(storedFor(stored, "robin").sets?.map(({ name }) => name)).toEqual(["lamp"]);
    expect(worldFor(world).sets?.map(({ name }) => name)).toEqual(["lamp"]);
    expect(storedFor(stored, "robin").setTrash?.map(({ name }) => name)).toEqual(["old lamp"]);
  });
  it.each([
    { right: "view", wrong: [] },
    { right: "edit", wrong: ["rights at /"] },
    { right: "admin", wrong: ["rights at /"] },
  ])("is a root page that offers the right to $right", ({ right, wrong }) => {
    const shown = {
      address: "/",
      facts: [{ name: "rights", values: [right], complete: true }],
      absent: [],
      alerts: [],
      deep: false,
    };
    const everything = installation({ grants: [grant("Parts", "admin")] });
    expect(compareShown(shown, storedFor(everything, "robin")).map((one) => one.subject)).toEqual(
      wrong,
    );
  });
  it("is what the explorer may choose from", () => {
    const { models, documents, views } = worldFor({ ...known(), person: "robin" });
    expect(models.map(({ name }) => name)).toEqual(["bolt"]);
    expect(documents?.map(({ name }) => name)).toEqual(["guide"]);
    expect(views).toEqual(["mine"]);
  });
  it.each([
    { page: "with all of it", branches: ["Small"], edits: true, wrong: [] },
    { page: "of the person before", branches: ["Parts", "clamp"], edits: true, wrong: ["tree"] },
    { page: "without a right they have", branches: ["Small"], edits: false, wrong: ["rights"] },
  ])("is compared with a page $page", ({ branches, edits, wrong }) => {
    const shown = {
      address: "/models/2",
      facts: [
        { name: "tree", values: branches, complete: true },
        { name: "rights", values: [edits ? "edit" : "view"], complete: true },
      ],
      absent: [],
      alerts: [],
      deep: false,
    };
    const found = compareShown(shown, storedFor(installation(), "robin"));
    expect(found.map(({ subject }) => subject.split(" ")[0])).toEqual(wrong);
  });
});

describe("access through the public API", () => {
  it("is right when everybody gets what they were given", () => {
    expect(compareAccess(installation())).toEqual([]);
  });
  it.each<{ what: string; person: Partial<StoredPerson>; found: [string, string] }>([
    {
      what: "a Model of another collection",
      person: { models: [...ROBIN.models, { id: 1, name: "anvil", role: "view" }] },
      found: ["exposed", "Model anvil to robin"],
    },
    {
      what: "a Model that is missing",
      person: { models: [] },
      found: ["withheld", "Model bolt to robin"],
    },
    {
      what: "more than the right to look",
      person: { models: [{ id: 2, name: "bolt", role: "admin" }] },
      found: ["exposed", "Model bolt to robin"],
    },
    {
      what: "less than the right to edit",
      person: { collections: [{ id: 2, name: "Small", role: "view" }] },
      found: ["withheld", "collection Parts/Small to robin"],
    },
    {
      what: "a deleted Model of another collection",
      person: { trash: [...ROBIN.trash, { id: 5, name: "wedge" }] },
      found: ["exposed", "deleted Model wedge to robin"],
    },
    {
      what: "a document at the root",
      person: { documents: [...ROBIN.documents, { id: 7, name: "draft", role: "view" }] },
      found: ["exposed", "document draft to robin"],
    },
    {
      what: "a Model that is not in the Library",
      person: { models: [...ROBIN.models, { id: 99, name: "ghost", role: "view" }] },
      found: ["exposed", "Model ghost to robin"],
    },
    {
      what: "a deleted Model among the live ones",
      person: { models: [...ROBIN.models, { id: 4, name: "hook", role: "edit" }] },
      found: ["exposed", "Model hook to robin"],
    },
    {
      what: "a deleted multipart set among the live ones",
      person: {
        sets: [...(ROBIN.sets ?? []), { id: 11, name: "old lamp", role: "edit", starred: false }],
      },
      found: ["exposed", "multipart set old lamp to robin"],
    },
    {
      what: "a multipart set of another collection",
      person: {
        sets: [...(ROBIN.sets ?? []), { id: 14, name: "vice", role: "view", starred: false }],
      },
      found: ["exposed", "multipart set vice to robin"],
    },
    {
      what: "a multipart set that is listed and does not open",
      person: { closedSets: [10] },
      found: ["withheld", "multipart set lamp to robin"],
    },
    {
      what: "a document of a hidden Model",
      person: { documents: [...ROBIN.documents, { id: 16, name: "plan", role: "view" }] },
      found: ["exposed", "document plan to robin"],
    },
    {
      what: "a deleted document of another collection",
      person: { documentTrash: [...ROBIN.documentTrash, { id: 12, name: "secret" }] },
      found: ["exposed", "deleted document secret to robin"],
    },
    {
      what: "a deleted document of a hidden Model",
      person: { documentTrash: [...ROBIN.documentTrash, { id: 13, name: "sheet" }] },
      found: ["exposed", "deleted document sheet to robin"],
    },
    {
      what: "a deleted document that is missing",
      person: { documentTrash: [] },
      found: ["withheld", "deleted document note to robin"],
    },
    {
      what: "a deleted multipart set of another collection",
      person: { setTrash: [...ROBIN.setTrash, { id: 15, name: "old vice" }] },
      found: ["exposed", "deleted multipart set old vice to robin"],
    },
    {
      what: "a hidden thing that answers to its address",
      person: { reached: ["Model anvil"] },
      found: ["exposed", "Model anvil to robin"],
    },
  ])("names $what", ({ person, found }) => {
    const discrepancies = compareAccess(installation(person));
    expect(discrepancies.map(({ kind, subject }) => [kind, subject])).toEqual([found]);
  });
  it("says nothing of a document that is listed to somebody who may see its Model", () => {
    const documents = [...ROBIN.documents, { id: 8, name: "manual", role: "edit" as const }];
    expect(compareAccess(installation({ documents }))).toEqual([]);
  });
});

describe("rights", () => {
  const judged = (intent: Intent, grants: Grant[]) =>
    compareStored(apply(known(), intent), installation({ grants })).map(({ subject }) => subject);
  it.each<{ what: string; intent: Intent; grants: Grant[] }>([
    {
      what: "a grant",
      intent: { do: "grant", person: "robin", grant: grant("Parts", "view", false) },
      grants: [...ROBIN.grants, grant("Parts", "view", false)],
    },
    {
      what: "a grant instead of another",
      intent: { do: "grant", person: "robin", grant: grant("Parts/Small", "admin") },
      grants: [grant("Parts/Small", "admin")],
    },
    {
      what: "a grant in every collection",
      intent: { do: "grant-all", person: "robin", role: "view" },
      grants: [...ROBIN.grants, grant("Parts")],
    },
    {
      what: "a grant that was withdrawn",
      intent: { do: "withdraw", person: "robin", collection: "Parts/Small" },
      grants: [],
    },
  ])("are judged after $what", ({ intent, grants }) => {
    const after = apply(known(), intent).people?.[0].grants ?? [];
    expect(after.map(({ collection, role }) => [collection, role]).toSorted()).toEqual(
      grants.map(({ collection, role }) => [collection, role]).toSorted(),
    );
    expect(judged(intent, after)).toEqual([]);
    expect(judged(intent, ROBIN.grants)).toEqual(["rights of robin"]);
  });
  it("follow a collection that gets another name", () => {
    const deleted = apply(known(), { do: "delete", models: ["bolt"] });
    const renamed = apply(deleted, { do: "rename-collection", collection: "Parts", to: "Shelf" });
    expect(renamed.people?.[0].grants).toEqual([grant("Shelf/Small", "edit")]);
    expect(renamed.trash.at(-1)?.contents?.collection).toBe("Shelf/Small");
    expect(renamed.documents?.map(({ collection }) => collection)).toEqual(["Shelf/Small", null]);
  });
  it("come back with a collection that they ended with", () => {
    const deleted = apply(known(), { do: "delete-collection", collection: "Parts" });
    expect(deleted.people?.[0].grants).toEqual([]);
    const restored = apply(deleted, { do: "restore-collection", collection: "Parts" });
    expect(restored.people?.[0].grants).toEqual(ROBIN.grants);
  });
  it.each<{ what: string; person: Partial<StoredPerson>; found: string[] }>([
    { what: "are kept", person: { views: ["mine"] }, found: [] },
    { what: "are lost", person: { views: [] }, found: ["missing saved view of robin: mine"] },
    {
      what: "are those of others",
      person: { views: ["mine", "ours"] },
      found: ["unexpected saved view of robin: ours"],
    },
  ])("tell when their saved views $what", ({ person, found }) => {
    expect(
      compareStored(known(), installation(person)).map(({ kind, subject }) => `${kind} ${subject}`),
    ).toEqual(found);
  });
  it.each<{ what: string; grants: Grant[]; listed: string[]; wrong: string[] }>([
    {
      what: "that they administer from above",
      grants: [grant("Parts", "admin")],
      listed: ["Small"],
      wrong: [],
    },
    {
      what: "that they administered itself",
      grants: [grant("Parts/Small", "admin")],
      listed: ["Small"],
      wrong: [],
    },
    {
      what: "that they only edited",
      grants: [grant("Parts/Small", "edit")],
      listed: [],
      wrong: [],
    },
    {
      what: "that they only edited, all the same",
      grants: [grant("Parts/Small", "edit")],
      listed: ["Small"],
      wrong: ["deleted collections of robin"],
    },
    {
      what: "that they administer, not at all",
      grants: [grant("Parts/Small", "admin")],
      listed: [],
      wrong: ["deleted collections of robin"],
    },
  ])("show in Trash a collection $what", ({ grants, listed, wrong }) => {
    const before = known(installation({ grants }));
    const world = apply(before, { do: "delete-collection", collection: "Parts/Small" });
    const left = grants.filter(({ collection }) => collection !== "Parts/Small");
    const stored = installation({ grants: left, trashedCollections: listed });
    const found = compareStored(world, stored).map(({ subject }) => subject);
    expect(found.filter((subject) => subject.startsWith("deleted collections"))).toEqual(wrong);
  });
  it("show in Trash no collection that only somebody else administered", () => {
    const robin = { ...ROBIN, grants: [] };
    const kim = { ...robin, name: "kim" };
    const administers = { ...kim, grants: [grant("Parts/Small", "admin")] };
    const before = known({ ...installation(), people: [robin, administers] });
    const world = apply(before, { do: "delete-collection", collection: "Parts/Small" });
    const people = [robin, { ...kim, trashedCollections: ["Small"] }];
    const found = compareStored(world, { ...installation(), people });
    const subjects = found.map(({ subject }) => subject);
    expect(subjects.filter((subject) => subject.startsWith("deleted collections"))).toEqual([]);
  });
  it("belong to somebody who exists", () => {
    const intent: Intent = { do: "withdraw", person: "nobody", collection: "Parts" };
    expect(() => apply(known(), intent)).toThrow(Impossible);
  });
  it("leave a favorite to the person who chose it", () => {
    const starred = apply(
      { ...known(), person: "robin" },
      { do: "edit", models: ["bolt"], set: { favorite: true } },
    );
    expect(starred.models[1]).toMatchObject({ favorite: true, fans: ["robin"] });
    expect(compareStored(starred, installation()).map(({ subject }) => subject)).toContain(
      "favorites of robin",
    );
  });
});
