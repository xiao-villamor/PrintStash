import { setsOf, twinOf } from "./compare-sets.ts";
import { allows, roleIn } from "./people.ts";
import type { MultipartSet, Part } from "./sets.ts";
import { quote, say, short } from "./words.ts";
import {
  isGcode,
  type About,
  type Action,
  type Doc,
  type Filed,
  type Grant,
  type Mark,
  type Model,
  type Order,
  type Papers,
  type Person,
  type Role,
  type Trashed,
  type TrashedCollection,
  type World,
  type Written,
} from "./world.ts";

export const KINDS = [
  "missing",
  "returned",
  "duplicated",
  "unexpected",
  "replaced",
  "bytes-changed",
  "field-changed",
  "half-applied",
  "refused-but-changed",
  "refused-in-silence",
  "work-failed",
  "api-error",
  "page-disagrees",
  "page-incomplete",
  "reload-disagrees",
  "command-missing",
  "command-extra",
  "command-wrong-file",
  "page-error",
  "console-error",
  "request-unhandled",
  "needless-error",
  "exposed",
  "withheld",
] as const;
export type Kind = (typeof KINDS)[number];

export type Discrepancy = { kind: Kind; subject: string; expected: string; found: string };

export type StoredModel = Model & {
  id: number;
  gcodes: number;
  fileIds: number[];
  role?: Role;
};
/** A document, and the Model that it is with, by its id. */
export type StoredDocument = Written & {
  id: number;
  collection: string | null;
  model: number | null;
  role?: Role;
};
export type StoredCollection = {
  id: number;
  path: string;
  address: string;
  description?: string;
  tags?: string[];
  cover?: string | null;
  role?: Role;
};

/** A multipart set. Its parts name every Model by its identity, also one that nobody may see. */
export type StoredSet = MultipartSet & { id: number; role?: Role };

type Given = { id: number; name: string; role: Role | null };
/**
 * What the public API gives to somebody who asks for it with their own session. `grants` is what
 * an administrator reads of their rights. `reached` is what they were not shown, and got by asking
 * for it directly.
 */
export type StoredPerson = {
  name: string;
  grants: Grant[];
  models: Given[];
  favorites: number[];
  trash: { id: number; name: string }[];
  collections: Given[];
  trashedCollections: string[];
  documents: Given[];
  sets?: (Given & { starred: boolean })[];
  views: string[];
  reached: string[];
};

/**
 * What the public API holds. A collection has a `path` of names and its product `address`. Its
 * description and tags are judged only where they were read, and so are the saved `views`, the
 * documents, the multipart `sets` and the `people`. If this is only what one of them may see, `seenBy` says who, and
 * a `role` what they may do.
 */
export type Stored = {
  models: StoredModel[];
  trash: { id: number; name: string; collection?: string | null }[];
  collections: StoredCollection[];
  trashedCollections: string[];
  views?: string[];
  documents?: StoredDocument[];
  documentTrash?: Pick<StoredDocument, "id" | "name" | "collection" | "model">[];
  sets?: StoredSet[];
  setTrash?: { id: number; name: string; collection: string | null }[];
  people?: StoredPerson[];
  seenBy?: string;
};

/**
 * One list a page shows, such as its Model cards. It is incomplete when the page says it
 * holds more than it lists, and then only what is listed can be judged.
 */
export type Fact = { name: string; values: string[]; complete: boolean };
/**
 * What a page shows. `deep` is whether the Library says that it includes the Models of
 * subfolders. `absent` names the facts that a drawn page of this address has, and this one lacks.
 */
export type Shown = {
  address: string;
  facts: Fact[];
  absent: string[];
  alerts: string[];
  deep: boolean;
};

/**
 * The commands a printer received since the last verdict, and every file it holds now.
 * A file is `fresh` when it was written since then.
 */
export type Printed = {
  commands: string[];
  files: { path: string; sha256: string; fresh: boolean }[];
};

/**
 * What the browser reported. `notices` counts those the user had when the request began, and
 * `recovered` says whether the same request succeeded later.
 *
 * `code` is the error code of an answer 409. `lookup` is the collection that a look-up asked
 * for, by its path or id or for its children, as `seenIn` names it. `reread` says whether the page has read the Library's list
 * again since the failure, or does not show the Library any more.
 */
export type Problem =
  | { kind: "page-error" | "console-error"; text: string }
  | {
      kind: "request";
      method: string;
      address: string;
      reason: string;
      code: string | null;
      lookup: string | null;
      notices: number;
      recovered: boolean;
      reread: boolean;
    };

export type Told = { action: Action; from: number; to: number | null };

/** What is left of a list without what was taken from it, one entry for each. */
export function minus<T>(from: T[], taken: T[], same: (a: T, b: T) => boolean): T[] {
  const left = [...taken];
  return from.filter((entry) => {
    const at = left.findIndex((other) => same(entry, other));
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}

const sameText = (a: string, b: string) => a === b;

function filesOf(expected: Model, found: StoredModel): Discrepancy[] {
  const same = (a: { sha256: string }, b: { sha256: string }) => a.sha256 === b.sha256;
  const gone = minus(expected.files, found.files, same);
  const added = minus(found.files, expected.files, same);
  const changed = gone.flatMap((file) => {
    const now = added.find(({ name }) => name === file.name);
    return now ? [{ file, now }] : [];
  });
  const lost = gone.filter((file) => !changed.some((pair) => pair.file === file));
  const extra = added.filter((file) => !changed.some(({ now }) => now === file));
  const subject = (name: string) => `file ${name} of ${expected.name}`;
  return [
    ...changed.map(({ file, now }) => ({
      kind: "bytes-changed" as const,
      subject: subject(file.name),
      expected: short(file.sha256),
      found: short(now.sha256),
    })),
    ...lost.map(({ name, sha256 }) => ({
      kind: "missing" as const,
      subject: subject(name),
      expected: short(sha256),
      found: "no such file",
    })),
    ...extra.map((file) => ({
      kind: expected.files.some((own) => same(own, file))
        ? ("duplicated" as const)
        : ("unexpected" as const),
      subject: subject(file.name),
      expected: `${expected.files.length} files`,
      found: `${found.files.length} files`,
    })),
  ];
}

const pictureOf = (cover: string | null = null) => (cover === null ? "automatic" : short(cover));

function detailsOf(expected: Model, found: StoredModel): Discrepancy[] {
  const read = (model: Model) => ({
    name: quote(model.name),
    description: quote(model.description),
    tags: say(model.tags),
    collection: quote(model.collection),
    favorite: String(model.favorite),
    cover: found.cover === undefined ? "" : pictureOf(model.cover),
  });
  const before = read(expected);
  const now = read(found);
  if (expected.cover === "new" && found.cover) before.cover = now.cover;
  const fields = ["name", "description", "tags", "collection", "favorite", "cover"] as const;
  return fields
    .filter((field) => before[field] !== now[field])
    .map((field) => ({
      kind: "field-changed" as const,
      subject: `${field} of ${expected.name}`,
      expected: before[field],
      found: now[field],
    }));
}

const differs = (subject: string, expected: string, found: string): Discrepancy[] =>
  expected === found ? [] : [{ kind: "field-changed", subject, expected, found }];

const marksWords = ({ label, status, notes, tags, recommended }: Mark) => ({
  label: quote(label),
  status: quote(status),
  notes: quote(notes),
  tags: say(tags),
  recommended: recommended === null ? "undecided" : String(recommended),
});

function marksOf(expected: Model, found: StoredModel): Discrepancy[] {
  const marks = expected.kept?.marks ?? [];
  const held = found.kept?.marks ?? [];
  const nameOf = ({ sha256 }: Mark) =>
    found.files.find((file) => file.sha256 === sha256)?.name ?? short(sha256);
  const same = (a: Mark, b: Mark) => {
    const [before, now] = [marksWords(a), marksWords(b)];
    if (before.recommended === "undecided") now.recommended = before.recommended;
    return a.sha256 === b.sha256 && JSON.stringify(before) === JSON.stringify(now);
  };
  const surplus = minus(held, marks, (a, b) => same(b, a));
  const wrong = minus(marks, held, same).flatMap((one) => {
    const now = surplus.find(({ sha256 }) => sha256 === one.sha256);
    if (!now) return [];
    const [before, after] = [marksWords(one), marksWords(now)];
    const fields = ["label", "status", "notes", "tags", "recommended"] as const;
    return fields
      .filter((field) => before[field] !== "undecided")
      .flatMap((field) =>
        differs(`${field} of file ${nameOf(one)} of ${expected.name}`, before[field], after[field]),
      );
  });
  const chosen = held.filter(({ recommended }) => recommended).length;
  const isOpen = marks.some(({ recommended }) => recommended === null) && found.files.some(isGcode);
  return isOpen || (chosen > 1 && !wrong.length)
    ? [...wrong, ...differs(`recommended files of ${expected.name}`, "1", String(chosen))]
    : wrong;
}

const UNJUDGED = new Set(["", "needs_test"]);
const GOOD = "known_good";

function afterPrinting(model: Model, { kept: now }: StoredModel, printed: string[]): Model {
  if (!model.kept) return model;
  const goodOf = (marks: Mark[] = [], sha256: string) =>
    marks.filter((one) => one.sha256 === sha256 && one.status === GOOD).length;
  const marks: Mark[] = [];
  for (const [at, one] of model.kept.marks.entries()) {
    const known = [...marks, ...model.kept.marks.slice(at)];
    const isGood =
      printed.includes(one.sha256) &&
      UNJUDGED.has(one.status) &&
      goodOf(known, one.sha256) < goodOf(now?.marks, one.sha256);
    marks.push(isGood ? { ...one, status: GOOD } : one);
  }
  return { ...model, kept: { ...model.kept, marks } };
}

function keptOf(expected: Model, found: StoredModel): Discrepancy[] {
  if (!expected.kept || !found.kept) return [];
  const [before, now] = [expected.kept, found.kept];
  return [
    ...differs(`source of ${expected.name}`, quote(before.source), quote(now.source)),
    ...marksOf(expected, found),
    ...differs(
      `trashed files of ${expected.name}`,
      say(names(before.trashedFiles)),
      say(names(now.trashedFiles)),
    ),
  ];
}

type Pair = { expected: Model; found: StoredModel };

/** Match what the user has with what is stored, by identity where it is known, then by name. */
export function pairModels(expected: Model[], stored: StoredModel[]) {
  const pairs: Pair[] = [];
  let lost = expected;
  let extra = stored;
  const match = (same: (model: Model, other: StoredModel) => boolean) => {
    for (const model of lost) {
      const found = extra.find((other) => same(model, other));
      if (!found) continue;
      pairs.push({ expected: model, found });
      lost = lost.filter((other) => other !== model);
      extra = extra.filter((other) => other !== found);
    }
  };
  match((model, other) => model.id === other.id);
  match(
    (model, other) =>
      model.name === other.name &&
      model.files.some(({ sha256 }) => other.files.some((file) => file.sha256 === sha256)),
  );
  match((model, other) => model.name === other.name);
  return { pairs, lost, extra };
}

function modelsOf(world: World, stored: Stored): Discrepancy[] {
  const { pairs, lost, extra } = pairModels(world.models, stored.models);
  const trashed = (name: string) => stored.trash.some((entry) => entry.name === name);
  const removed = [...world.trash.map(({ name }) => name), ...world.purged];
  const surplus = (name: string) => {
    if (world.models.some((model) => model.name === name)) return "duplicated" as const;
    return removed.includes(name) ? ("returned" as const) : ("unexpected" as const);
  };
  return [
    ...pairs.flatMap(({ expected, found }) => [
      ...(expected.id !== null && expected.id !== found.id
        ? [
            {
              kind: "replaced" as const,
              subject: `Model ${expected.name}`,
              expected: `/models/${expected.id}`,
              found: `/models/${found.id}`,
            },
          ]
        : []),
      ...detailsOf(expected, found),
      ...filesOf(expected, found),
      ...keptOf(afterPrinting(expected, found, world.printed ?? []), found),
    ]),
    ...lost.map(({ name }) => ({
      kind: "missing" as const,
      subject: `Model ${name}`,
      expected: "in the Library",
      found: trashed(name) ? "in Trash" : "nowhere",
    })),
    ...extra.map(({ name }) => ({
      kind: surplus(name),
      subject: `Model ${name}`,
      expected: `${world.models.filter((model) => model.name === name).length} in the Library`,
      found: `${stored.models.filter((model) => model.name === name).length} in the Library`,
    })),
  ];
}

function trashOf(world: World, stored: Stored): Discrepancy[] {
  const byName = (a: { name: string }, b: { name: string }) => a.name === b.name;
  const inLibrary = (name: string) =>
    stored.models.filter((model) => model.name === name).length >
    world.models.filter((model) => model.name === name).length;
  const wanted = (name: string) => world.models.some((model) => model.name === name);
  const lost = minus<{ name: string }>(world.trash, stored.trash, byName);
  const extra = minus<{ name: string }>(stored.trash, world.trash, byName);
  return [
    ...lost
      .filter(({ name }) => !inLibrary(name))
      .map(({ name }) => ({
        kind: "missing" as const,
        subject: `Model ${name}`,
        expected: "in Trash",
        found: "nowhere",
      })),
    ...extra
      .filter(({ name }) => !wanted(name) || stored.models.some((model) => model.name === name))
      .map(({ name }) => ({
        kind: world.purged.includes(name)
          ? ("returned" as const)
          : wanted(name) || world.trash.some((entry) => entry.name === name)
            ? ("duplicated" as const)
            : ("unexpected" as const),
        subject: `Model ${name}`,
        expected: "not in Trash",
        found: "in Trash",
      })),
  ];
}

/** The last part of a path, which is what the page writes. */
export const leaf = (path: string) => path.slice(path.lastIndexOf("/") + 1);

const listedInTrash = (entries: TrashedCollection[]) =>
  entries
    .filter(
      ({ collection }) => !entries.some((above) => collection.startsWith(`${above.collection}/`)),
    )
    .map(({ collection }) => leaf(collection));

function collectionsOf(world: World, stored: Stored): Discrepancy[] {
  const paths = stored.collections.map(({ path }) => path);
  const buried = world.trashedCollections.flatMap((entry) => entry.paths);
  const trashed = listedInTrash(world.trashedCollections);
  return [
    ...minus(world.collections, paths, sameText).map((path) => ({
      kind: "missing" as const,
      subject: `collection ${path}`,
      expected: "in the Library",
      found: stored.trashedCollections.includes(leaf(path)) ? "in Trash" : "nowhere",
    })),
    ...minus(paths, world.collections, sameText).map((path) => ({
      kind: world.collections.includes(path)
        ? ("duplicated" as const)
        : buried.includes(path)
          ? ("returned" as const)
          : ("unexpected" as const),
      subject: `collection ${path}`,
      expected: "not in the Library",
      found: "in the Library",
    })),
    ...minus(trashed, stored.trashedCollections, sameText)
      .filter((name) => !paths.some((path) => leaf(path) === name))
      .map((name) => ({
        kind: "missing" as const,
        subject: `collection ${name}`,
        expected: "in Trash",
        found: "nowhere",
      })),
    ...minus(stored.trashedCollections, trashed, sameText)
      .filter((name) => !world.collections.some((path) => leaf(path) === name))
      .map((name) => ({
        kind: "returned" as const,
        subject: `collection ${name}`,
        expected: "not in Trash",
        found: "in Trash",
      })),
  ];
}

function aboutOf({ about = [] }: World, { collections }: Stored): Discrepancy[] {
  return about.flatMap(({ collection, description, tags, cover }) => {
    const found = collections.find(({ path }) => path === collection);
    if (found?.description === undefined || found.tags === undefined) return [];
    return [
      ...differs(
        `description of collection ${collection}`,
        quote(description),
        quote(found.description),
      ),
      ...differs(`tags of collection ${collection}`, say(tags), say(found.tags)),
      ...(found.cover === undefined
        ? []
        : differs(`cover of collection ${collection}`, pictureOf(cover), pictureOf(found.cover))),
    ];
  });
}

function viewsOf({ views: expected }: World, { views: found }: Stored): Discrepancy[] {
  return expected && found ? listOf("saved view", expected, found) : [];
}

function listOf(what: string, expected: string[], found: string[]): Discrepancy[] {
  return [
    ...minus(expected, found, sameText).map((name) => ({
      kind: "missing" as const,
      subject: `${what} ${name}`,
      expected: "saved",
      found: "nowhere",
    })),
    ...minus(found, expected, sameText).map((name) => ({
      kind: expected.includes(name) ? ("duplicated" as const) : ("unexpected" as const),
      subject: `${what} ${name}`,
      expected: `${expected.length} ${what}s`,
      found: `${found.length} ${what}s`,
    })),
  ];
}

const sayGrants = (grants: Grant[]) =>
  say(
    grants.map(
      ({ collection, role, deep }) => `${role} ${collection}${deep ? " and all in it" : ""}`,
    ),
  );

function rightsOf(world: World, person: Person, stored: Stored): Discrepancy[] {
  const found = stored.people?.find(({ name }) => name === person.name);
  if (!found) return [];
  const { name } = person;
  const canSee = (collection: string | null) => roleIn(found.grants, collection) !== null;
  const favorites = world.models
    .filter(({ fans, collection }) => fans?.includes(name) && canSee(collection))
    .map((model) => model.name);
  const starred = stored.models.filter(({ id }) => found.favorites.includes(id));
  const buried = world.trashedCollections.filter(
    ({ collection, grants = [] }) =>
      roleIn(person.grants, collection) === "admin" ||
      grants.some(
        (one) => one.person === name && one.collection === collection && one.role === "admin",
      ),
  );
  return [
    ...differs(`rights of ${name}`, sayGrants(person.grants), sayGrants(found.grants)),
    ...differs(`favorites of ${name}`, say(favorites), say(names(starred))),
    ...(found.sets && world.sets
      ? differs(
          `favorite multipart sets of ${name}`,
          say(
            names(
              world.sets.filter(
                ({ fans, collection }) => fans?.includes(name) && canSee(collection),
              ),
            ),
          ),
          say(names(found.sets.filter(({ starred }) => starred))),
        )
      : []),
    ...differs(
      `deleted collections of ${name}`,
      say(listedInTrash(buried)),
      say(found.trashedCollections),
    ),
    ...listOf(`saved view of ${name}:`, person.views, found.views),
  ];
}

const nameOfPaper = (name: string, home: string | null) =>
  home === null ? `document ${name}` : `document ${name} of ${home}`;

function papersOf(
  home: string | null,
  kept: Filed[],
  trashed: Filed[],
  held: StoredDocument[],
  buried: { id: number; name: string }[],
): Discrepancy[] {
  const pairs = kept.map((expected) => ({
    expected,
    found:
      held.find(({ id }) => id === expected.id) ??
      held.find(({ name, id }) => name === expected.name && !kept.some((one) => one.id === id)),
  }));
  const paired = pairs.map(({ found }) => found);
  const subject = (name: string) => nameOfPaper(name, home);
  const [lost, extra] = [
    minus<{ name: string }>(trashed, buried, (a, b) => a.name === b.name),
    minus<{ name: string }>(buried, trashed, (a, b) => a.name === b.name),
  ];
  return [
    ...pairs.flatMap(({ expected, found }): Discrepancy[] => {
      const about = subject(expected.name);
      if (!found) {
        const now = buried.some(({ name }) => name === expected.name) ? "in Trash" : "nowhere";
        return [{ kind: "missing", subject: about, expected: "in its place", found: now }];
      }
      const place = home === null;
      return [
        ...differs(`name of ${about}`, quote(expected.name), quote(found.name)),
        ...(expected.holds === "unknown" ||
        (expected.content === found.content && expected.holds === found.holds)
          ? []
          : [
              {
                kind:
                  expected.holds === "file"
                    ? ("bytes-changed" as const)
                    : ("field-changed" as const),
                subject: `${expected.holds} of ${about}`,
                expected:
                  expected.holds === "file" ? short(expected.content) : quote(expected.content),
                found: found.holds === "file" ? short(found.content) : quote(found.content),
              },
            ]),
        ...(place
          ? differs(`collection of ${about}`, quote(expected.collection), quote(found.collection))
          : []),
      ];
    }),
    ...held
      .filter((one) => !paired.includes(one))
      .map(({ name }) => ({
        kind: kept.some((one) => one.name === name)
          ? ("duplicated" as const)
          : trashed.some((one) => one.name === name)
            ? ("returned" as const)
            : ("unexpected" as const),
        subject: subject(name),
        expected: `${kept.length} documents`,
        found: `${held.length} documents`,
      })),
    ...lost
      .filter(({ name }) => !held.some((one) => one.name === name))
      .map(({ name }) => ({
        kind: "missing" as const,
        subject: subject(name),
        expected: "in Trash",
        found: "nowhere",
      })),
    ...extra
      .filter(({ name }) => !kept.some((one) => one.name === name))
      .map(({ name }) => ({
        kind: "unexpected" as const,
        subject: subject(name),
        expected: "not in Trash",
        found: "in Trash",
      })),
  ];
}

function documentsOf(world: World, stored: Stored): Discrepancy[] {
  const { documents: held, documentTrash: buried = [] } = stored;
  if (!held || !world.documents) return [];
  const loose = papersOf(
    null,
    world.documents,
    world.trashedDocuments ?? [],
    held.filter(({ model }) => model === null),
    buried.filter(({ model }) => model === null),
  );
  const kept = pairModels(world.models, stored.models).pairs.flatMap(({ expected, found }) => {
    const of = ({ model }: { model: number | null }) => model === found.id;
    const filed = (one: Doc): Filed => ({ ...one, collection: null });
    const { kept: papers = [], trashed = [] } = expected.papers ?? {};
    return expected.papers
      ? papersOf(
          expected.name,
          papers.map(filed),
          trashed.map(filed),
          held.filter(of),
          buried.filter(of),
        )
      : [];
  });
  return [...loose, ...kept];
}

/** Everything the store has wrong about one world. */
export function compareStored(world: World, stored: Stored): Discrepancy[] {
  return [
    ...modelsOf(world, stored),
    ...trashOf(world, stored),
    ...collectionsOf(world, stored),
    ...aboutOf(world, stored),
    ...viewsOf(world, stored),
    ...documentsOf(world, stored),
    ...setsOf(world, stored),
    ...(world.people ?? []).flatMap((person) => rightsOf(world, person, stored)),
  ];
}

type Listed = { id: number; name: string; collection: string | null };

/**
 * Whatever the public API gives to a person that they may not see, and whatever it keeps from
 * them. What they may do follows from their grants and from where things are, as an administrator
 * reads both.
 */
export function compareAccess(stored: Stored): Discrepancy[] {
  return (stored.people ?? []).flatMap((person) => {
    const compared = (what: string, all: Listed[], given: Partial<Given>[], needsRole = true) =>
      all.flatMap(({ id, name, collection }): Discrepancy[] => {
        const role = roleIn(person.grants, collection);
        const found = given.find((one) => one.id === id);
        const now = needsRole ? (found?.role ?? null) : null;
        const gets = !found ? "nothing" : (now ?? "listed");
        const owed = role === null ? "nothing" : needsRole ? role : "listed";
        if (owed === gets) return [];
        const isMore = found && (role === null || (now !== null && !allows(role, now)));
        const kind = isMore ? "exposed" : "withheld";
        return [
          { kind, subject: `${what} ${name} to ${person.name}`, expected: owed, found: gets },
        ];
      });
    return [
      ...compared("Model", stored.models, person.models),
      ...compared(
        "deleted Model",
        stored.trash.map((one) => ({ ...one, collection: one.collection ?? null })),
        person.trash,
        false,
      ),
      ...compared(
        "collection",
        stored.collections.map(({ id, path }) => ({ id, name: path, collection: path })),
        person.collections,
      ),
      ...compared(
        "document",
        (stored.documents ?? []).filter(({ model }) => model === null),
        person.documents,
      ),
      ...(person.sets ? compared("multipart set", stored.sets ?? [], person.sets) : []),
      ...person.reached.map((what) => ({
        kind: "exposed" as const,
        subject: `${what} to ${person.name}`,
        expected: "nothing",
        found: "an answer",
      })),
    ];
  });
}

const UPLOAD = "POST /server/files/upload";
const START = /^POST \/printer\/print\/start\?(?:.*&)?filename=([^&]+)/;

/** Everything a printer received that differs from what the user confirmed. */
export function comparePrinted(orders: Order[], { commands, files }: Printed): Discrepancy[] {
  const uploads = commands.filter((line) => line === UPLOAD).length;
  const others = commands.filter((line) => line !== UPLOAD && !START.test(line));
  const startsOf = commands.flatMap((line) => {
    const path = START.exec(line)?.[1];
    if (path === undefined) return [];
    const name = decodeURIComponent(path.replaceAll("+", " "));
    return [files.find((file) => file.path === name)?.sha256 ?? `unknown file ${name}`];
  });
  const wanted = orders.filter(({ start }) => start).map(({ sha256 }) => sha256);
  const absent = minus(wanted, startsOf, sameText);
  const surplus = minus(startsOf, wanted, sameText);
  const swapped = Math.min(absent.length, surplus.length);
  const fresh = files.filter((file) => file.fresh).map(({ sha256 }) => sha256);
  const undelivered = [...new Set(orders.map(({ sha256 }) => sha256))].filter(
    (sha256) => !fresh.includes(sha256),
  );
  const finding = (kind: Kind, subject: string, expected: string, found: string) => ({
    kind,
    subject,
    expected,
    found,
  });
  return [
    ...(uploads >= orders.length ? undelivered : []).map((sha256) =>
      finding("command-wrong-file", "file sent to the printer", short(sha256), "other bytes"),
    ),
    ...absent
      .slice(0, swapped)
      .map((sha256, at) =>
        finding("command-wrong-file", "started print", short(sha256), short(surplus[at])),
      ),
    ...absent
      .slice(swapped)
      .map((sha256) => finding("command-missing", "start", short(sha256), "nothing")),
    ...surplus
      .slice(swapped)
      .map((sha256) => finding("command-extra", "start", "nothing", short(sha256))),
    ...(uploads < orders.length
      ? [finding("command-missing", "upload", `${orders.length} uploads`, `${uploads} uploads`)]
      : []),
    ...(uploads > orders.length
      ? [finding("command-extra", "upload", `${orders.length} uploads`, `${uploads} uploads`)]
      : []),
    ...others.map((line) => finding("command-extra", "printer", "nothing", line)),
  ];
}

type Scope = { models: StoredModel[]; sets: StoredSet[]; folders: StoredCollection[] };

const NEUTRAL = new Set(["type", "sort", "c", "cid", "v"]);

function scopeOf(url: URL, deep: boolean, stored: Stored): Scope | null {
  const { models, sets = [], collections } = stored;
  const parent = url.searchParams.get("c");
  const at = collections.find(({ address }) => address === parent);
  if (parent !== null && !at) return null;
  const inside = at ? `${at.path}/` : "";
  const isListed = ({ collection }: { collection: string | null }) =>
    collection === (at?.path ?? null) ||
    (deep && (collection === null ? !at : collection.startsWith(inside)));
  return {
    models: models.filter(isListed),
    sets: sets.filter(isListed),
    folders: collections.filter(
      ({ path }) => path.startsWith(inside) && !path.slice(inside.length).includes("/"),
    ),
  };
}

const names = (entries: { name: string }[]) => entries.map(({ name }) => name);
const leaves = (entries: StoredCollection[]) => entries.map(({ path }) => leaf(path));

const modelAt = (address: string, { models }: Stored) => {
  const id = /^\/models\/(\d+)$/.exec(new URL(address, "http://page").pathname)?.[1];
  return { asked: id !== undefined, model: models.find((entry) => String(entry.id) === id) };
};

const FILTERS_OF_SIDEBAR = [
  "favorites",
  "tag",
  "printer_id",
  "printer_presence",
  "file_type",
  "material_type",
  "slicer_name",
  "printer_model",
  "revision_status",
  "print_outcome",
  "storage",
  "printed",
  "has_similar_candidates",
  "uploaded_after",
  "uploaded_before",
  "printed_after",
  "printed_before",
  "print_duration_min_s",
  "print_duration_max_s",
];

type Owed = { may: string[]; must: string[] };
const exactly = (values: string[]): Owed => ({ may: values, must: values });

const MARKDOWN = /[\\*_#`~[\]<>|+!\n-]|^\d+\./;
const STATUS_WORDS = new Map([
  ["", "Unmarked"],
  ["known_good", "Known good"],
  ["needs_test", "Needs test"],
  ["failed", "Failed"],
  ["archived", "Archived"],
]);

const stateOf = ({ label, status, recommended }: Mark): string =>
  [label, STATUS_WORDS.get(status) ?? status, recommended ? "Recommended" : ""]
    .filter(Boolean)
    .join(" ");

function owedOfCollection(url: URL, { collections }: Stored): Map<string, Owed> {
  const open = collections.find(({ address }) => address === url.searchParams.get("c"));
  const owed = new Map<string, Owed>();
  if (open?.tags !== undefined) owed.set("collection tags", exactly(open.tags));
  if (open?.description !== undefined && !MARKDOWN.test(open.description))
    owed.set("collection description", exactly(open.description ? [open.description] : []));
  return owed;
}

const PLAIN_TEXT = /^[^\n]*$/;

function owedOfDocuments(url: URL, { collections, models, documents }: Stored): Map<string, Owed> {
  const owed = new Map<string, Owed>();
  if (!documents) return owed;
  const { pathname, searchParams } = url;
  const asked = searchParams.get("c");
  const open = collections.find(({ address }) => address === asked);
  const isInside = ({ collection, model }: StoredDocument) =>
    model === null &&
    (asked === null || (open !== undefined && `${collection}/`.startsWith(`${open.path}/`)));
  if (pathname === "/") owed.set("documents", exactly(names(documents.filter(isInside))));
  const [, kind, id] = /^\/(models|documents)\/(\d+)$/.exec(pathname) ?? [];
  if (kind === "models") {
    const isHeld = models.some((model) => String(model.id) === id);
    const attached = documents.filter(({ model }) => String(model) === id);
    owed.set("attachments", exactly(isHeld ? names(attached) : []));
  }
  if (kind !== "documents") return owed;
  const document = documents.find((one) => String(one.id) === id);
  owed.set("document name", exactly(document ? [document.name] : []));
  const isPlain =
    document?.holds === "text" &&
    PLAIN_TEXT.test(document.content) &&
    !MARKDOWN.test(document.content);
  if (!document || isPlain)
    owed.set("document text", exactly(document?.content ? [document.content] : []));
  return owed;
}

function partAs({ name, quantity, choices }: Part, models: StoredModel[]): string {
  const known = choices.flatMap((id) => models.find((model) => model.id === id)?.name ?? []);
  const others = choices.slice(known.length).map(() => "unavailable");
  return `${quantity} ${name}: ${[...known, ...others].join(" or ")}`;
}

function owedOfSet({ pathname }: URL, { sets, models }: Stored): Map<string, Owed> {
  const [, id] = /^\/multipart-models\/(\d+)$/.exec(pathname) ?? [];
  if (id === undefined || !sets) return new Map();
  const set = sets.find((one) => String(one.id) === id);
  const only = (value: string | null | undefined) => exactly(value ? [value] : []);
  return new Map([
    ["set name", only(set?.name)],
    ["set collection", only(set?.collection)],
    ["set tags", exactly(set?.tags ?? [])],
    ["parts", exactly((set?.parts ?? []).map((part) => partAs(part, models)))],
  ]);
}

const editor = (role: Role | undefined) =>
  role === undefined || allows(role, "edit") ? "edit" : "view";

function rightsAt(url: URL, stored: Stored): Map<string, Owed> {
  const { collections, models, documents = [], sets = [] } = stored;
  const [, kind, id] = /^\/(models|documents|multipart-models)\/(\d+)$/.exec(url.pathname) ?? [];
  const list = kind === "models" ? models : kind === "documents" ? documents : sets;
  const thing = list.find((one) => String(one.id) === id);
  if (thing) return new Map([["rights", exactly([editor(thing.role)])]]);
  if (url.pathname !== "/") return new Map([["rights", exactly([])]]);
  const asked = url.searchParams.get("c");
  const open = collections.find(({ address }) => address === asked);
  if (asked !== null)
    return new Map([["rights", exactly([open ? (open.role ?? "admin") : "view"])]]);
  return new Map([["rights", exactly([stored.seenBy === undefined ? "admin" : "view"])]]);
}

function branchesOf({ pathname, searchParams }: URL, { models, sets = [], collections }: Stored) {
  const entries = [...models, ...sets];
  const branches = (held: (StoredModel | StoredSet)[], paths: string[]) => {
    const folders = [...new Set(paths.map((path) => path.split("/")[0]))];
    const loose = names(held.filter(({ collection }) => collection === null));
    return { tree: [...folders, ...loose], "folder tree": folders };
  };
  const all = branches(
    entries,
    collections.map(({ path }) => path),
  );
  const narrowed = FILTERS_OF_SIDEBAR.filter((key) => pathname === "/" && searchParams.has(key));
  const starred = entries.filter(({ favorite }) => favorite);
  const byFavorite = narrowed.join() === "favorites" && searchParams.get("favorites") === "true";
  const matching = branches(
    byFavorite ? starred : [],
    byFavorite ? starred.flatMap(({ collection }) => collection ?? []) : [],
  );
  const owed = (fact: "tree" | "folder tree"): [string, Owed] => [
    fact,
    {
      may: (byFavorite ? matching : all)[fact],
      must: (narrowed.length ? matching : all)[fact],
    },
  ];
  return [owed("tree"), owed("folder tree")];
}

function owedBy(address: string, deep: boolean, stored: Stored): Map<string, Owed> {
  const url = new URL(address, "http://page");
  const owed = new Map<string, Owed>([
    ...branchesOf(url, stored),
    ["deleted Models", exactly(names(stored.trash))],
    ["deleted collections", exactly(stored.trashedCollections)],
    ["deleted multipart sets", exactly(names(stored.setTrash ?? []))],
    ...owedOfCollection(url, stored),
    ...owedOfDocuments(url, stored),
    ...owedOfSet(url, stored),
    ...rightsAt(url, stored),
  ]);
  const plain =
    [...url.searchParams.keys()].every((key) => NEUTRAL.has(key)) &&
    (url.searchParams.get("type") ?? "all") === "all";
  const scope = plain ? scopeOf(url, deep, stored) : null;
  const cards = [...(scope?.models ?? stored.models), ...(scope?.sets ?? stored.sets ?? [])];
  const folders = leaves(scope?.folders ?? stored.collections);
  owed.set("cards", { may: names(cards), must: scope ? names(cards) : [] });
  owed.set("folders", { may: folders, must: scope ? folders : [] });
  if (scope) {
    const counts = scope.folders.map(({ path }) => {
      const inside = stored.models.filter(({ collection }) =>
        `${collection}/`.startsWith(`${path}/`),
      );
      return `${leaf(path)} ${inside.length}`;
    });
    owed.set("folder counts", exactly(counts));
    owed.set("total", exactly([String(cards.length)]));
  }
  const { asked, model } = modelAt(address, stored);
  if (!asked) return owed;
  const only = (value: string | null | undefined) => exactly(value ? [value] : []);
  owed.set("name", only(model?.name));
  owed.set("description", only(model?.description));
  owed.set("collection", only(model?.collection?.replaceAll("/", " / ")));
  owed.set("tags", exactly((model?.tags ?? []).flatMap((tag) => tag.split(/\s+/))));
  owed.set("favorite", only(model && String(model.favorite)));
  owed.set("revisions", only(model && String(model.gcodes)));
  if (model?.kept) {
    const { files } = model;
    const revisions = model.kept.marks.filter(({ sha256 }) =>
      files.some((file) => file.sha256 === sha256 && isGcode(file)),
    );
    owed.set("source", exactly(model.kept.source ? ["linked"] : []));
    owed.set("revision states", exactly(revisions.map(stateOf)));
  }
  return owed;
}

function undrawn({ address, absent, alerts }: Shown, stored: Stored): Discrepancy[] {
  const { asked, model } = modelAt(address, stored);
  if (alerts.length || (asked && !model)) return [];
  const owed = absent.filter((name) => name !== "collection" || model?.collection);
  if (!owed.length) return [];
  return [
    {
      kind: "page-incomplete",
      subject: `page at ${address}`,
      expected: `${say(owed)}, or an alert`,
      found: "neither",
    },
  ];
}

/** Everything a page shows that the store does not hold, or leaves out. */
export function compareShown(shown: Shown, stored: Stored): Discrepancy[] {
  const { address, facts, deep } = shown;
  const owed = owedBy(address, deep, stored);
  const wrong = facts.flatMap(({ name, values, complete }) => {
    const rule = owed.get(name);
    if (!rule) return [];
    const extra = minus(values, rule.may, sameText);
    const absent = complete ? minus(rule.must, values, sameText) : [];
    if (!extra.length && !absent.length) return [];
    return [
      {
        kind: "page-disagrees" as const,
        subject: `${name} at ${address}`,
        expected: say(absent.length ? [...minus(values, extra, sameText), ...absent] : rule.may),
        found: say(values),
      },
    ];
  });
  return [...wrong, ...undrawn(shown, stored)];
}

/** Everything that a page shows differently once it is loaded again. */
export function compareReload(shown: Shown, reloaded: Shown): Discrepancy[] {
  return shown.facts.flatMap(({ name, values, complete }) => {
    const again = reloaded.facts.find((fact) => fact.name === name);
    if (again && (!complete || !again.complete || say(values) === say(again.values))) return [];
    return [
      {
        kind: "reload-disagrees" as const,
        subject: `${name} at ${shown.address}`,
        expected: say(values),
        found: again ? say(again.values) : "not shown",
      },
    ];
  });
}

/** Refused actions for which no notice reached the user. */
export function compareTold(refused: Told[], notices: string[]): Discrepancy[] {
  return refused
    .filter(({ from, to }) => notices.slice(from, to ?? undefined).length === 0)
    .map(({ action }) => ({
      kind: "refused-in-silence" as const,
      subject: action.intent.do,
      expected: "a notice",
      found: "nothing",
    }));
}

const THUMBNAILS = /^\/api\/v1\/models\/browse\/thumbnails(?:\?|$)/;

const isOutdatedRead = ({ method, address, reason, code }: Problem & { kind: "request" }) =>
  method === "GET" &&
  THUMBNAILS.test(address) &&
  reason === "status 409" &&
  code === "browse_refresh_required";

const ENDLESS_REFUSALS = 10;

/**
 * Thumbnails that go on being refused, although the page reads the list again each time. The
 * limit is far more than one action can need.
 */
export function compareRefusals(problems: Problem[]): Discrepancy[] {
  const outdated = problems.filter(
    (problem) => problem.kind === "request" && isOutdatedRead(problem),
  );
  if (outdated.length <= ENDLESS_REFUSALS) return [];
  return [
    {
      kind: "request-unhandled",
      subject: "thumbnails of the Library",
      expected: "an answer once the list is read again",
      found: "refused again and again",
    },
  ];
}

const RESOURCE =
  /^\/api\/v1\/((?:models|files|collections|documents|multipart-models)\/\d+)(?=[/?]|$)/;

/** The name the user knows a resource by, and the resource that stays the same if it is renamed. */
export type Seen = Map<string, SeenAs>;
type SeenAs = { name: string; identity: string };

/**
 * What the public API and the pages can be asked for. A page of the Library is named by the
 * address of its collection.
 */
export function seenIn({ models, collections, documents = [], sets = [] }: Stored): Seen {
  const own = (resource: string, name: string): [string, SeenAs] => [
    resource,
    { name, identity: resource },
  ];
  return new Map([
    ...models.flatMap(({ id, name, fileIds }) => [
      own(`models/${id}`, name),
      ...fileIds.map((file) => own(`files/${file}`, name)),
    ]),
    ...documents.map(({ id, name }) => own(`documents/${id}`, name)),
    ...sets.map(({ id, name }) => own(`multipart-models/${id}`, name)),
    ...collections.flatMap(({ id, path, address }): [string, SeenAs][] => {
      const [resource, seen] = own(`collections/${id}`, path);
      return [
        [resource, seen],
        [`?c=${address}`, seen],
      ];
    }),
  ]);
}

/**
 * What was seen before and is not stored any more. The old address of a collection that was
 * renamed or moved is not gone: whoever asks for it asks for something that still exists.
 */
export function goneFrom(seen: Seen, stored: Stored): Map<string, string> {
  const held = seenIn(stored);
  return new Map(
    [...seen]
      .filter(([resource, { identity }]) => !held.has(resource) && !held.has(identity))
      .map(([resource, { name }]) => [resource, name]),
  );
}

function pageOf(address: string): string {
  const { pathname, searchParams } = new URL(address, "http://page");
  return pathname === "/" ? `?c=${searchParams.get("c") ?? ""}` : pathname.slice(1);
}

/** A page of a Model or collection that its user has just deleted, which should have closed. */
export function compareStay({ address, alerts }: Shown, gone: Map<string, string>): Discrepancy[] {
  const name = gone.get(pageOf(address));
  if (name === undefined) return [];
  return [
    {
      kind: "page-disagrees",
      subject: `page at ${address}`,
      expected: `another page, as ${name} is deleted`,
      found: alerts.join("; ") || "still open",
    },
  ];
}

/**
 * Errors of the page, and failed requests that it neither repeated nor told the user about.
 *
 * `gone` is what is deleted. A page may ask for that once more and be answered 404, and then an
 * error is what the user must not see, unless something else is `troubled`. A look-up of a
 * collection in `taken`, which somebody else deleted, is not accepted, and says so: it is
 * another failure than a look-up of a collection that is still there or was renamed.
 *
 * The product answers 409 when what a page may see changed while its thumbnails were read, and
 * the page must then read the Library's list again.
 */
export function compareProblems(
  problems: Problem[],
  notices: string[],
  { address, alerts }: Shown,
  {
    gone,
    troubled,
    taken = [],
  }: { gone: Map<string, string>; troubled: boolean; taken?: string[] },
): Discrepancy[] {
  const here = pageOf(address);
  return problems.flatMap((problem): Discrepancy[] => {
    if (problem.kind !== "request")
      return [
        { kind: problem.kind, subject: "browser", expected: "no error", found: problem.text },
      ];
    if (problem.recovered || (isOutdatedRead(problem) && problem.reread)) return [];
    const [, named = ""] = RESOURCE.exec(problem.address) ?? [];
    const asked = problem.lookup ?? named;
    const read = problem.method === "GET" && problem.reason === "status 404";
    const told = [...alerts, ...notices.slice(problem.notices)];
    const path = `${gone.get(asked)}/`;
    const foreign = problem.lookup !== null && taken.some((one) => path.startsWith(`${one}/`));
    if (read && gone.has(asked) && !foreign && !gone.has(here)) {
      if (troubled || !told.length) return [];
      const subject = `${problem.method} ${problem.address}`;
      const expected = `no error, as ${gone.get(asked)} is deleted`;
      return [{ kind: "needless-error", subject, expected, found: told.join("; ") }];
    }
    if (told.length) return [];
    return [
      {
        kind: "request-unhandled",
        subject: `${problem.method} ${problem.address}`,
        expected:
          read && foreign
            ? "a notice, as somebody else deleted it"
            : "a notice or a successful retry",
        found: problem.reason,
      },
    ];
  });
}

const modelOf = ({
  id,
  name,
  description,
  tags,
  collection,
  favorite,
  cover,
  files,
  kept,
}: StoredModel): Model => ({
  id,
  name,
  description,
  tags,
  collection,
  favorite,
  cover,
  files,
  kept,
});

const aboutIn = ({ collections }: Stored): About[] =>
  collections.flatMap(({ path, description, tags, cover }) =>
    description === undefined || tags === undefined
      ? []
      : [{ collection: path, description, tags, cover }],
  );

const lostTo = (documents: Doc[], held: { id: number }[]) =>
  documents.filter(({ id }) => !held.some((one) => one.id === id));

function buriedAs(
  known: Doc[],
  { id, name }: { id: number; name: string },
): Omit<Filed, "collection"> {
  const before = known.find((one) => one.id === id) ?? known.find((one) => one.name === name);
  return before ? { ...before, id, name } : { id, name, holds: "unknown", content: "" };
}

function papersIn(before: Model | undefined, id: number, stored: Stored): Papers | undefined {
  const { documents, documentTrash = [] } = stored;
  if (!documents) return undefined;
  const { kept: held = [], trashed = [] } = before?.papers ?? {};
  const known = [...trashed, ...lostTo(held, documents)];
  return {
    kept: documents
      .filter(({ model }) => model === id)
      .map(({ id: own, name, holds, content }) => ({ id: own, name, holds, content })),
    trashed: documentTrash
      .filter(({ model }) => model === id)
      .map((entry) => buriedAs(known, entry)),
  };
}

function filedIn(world: World, { documents, documentTrash = [], collections }: Stored) {
  if (!documents) return {};
  const trashed = world.trashedDocuments ?? [];
  const known = [...trashed, ...lostTo(world.documents ?? [], documents)];
  const isLive = (at: string | null) => collections.some(({ path }) => path === at);
  return {
    documents: documents
      .filter(({ model }) => model === null)
      .map(({ id, name, holds, content, collection }) => ({
        id,
        name,
        holds,
        content,
        collection,
      })),
    trashedDocuments: documentTrash
      .filter(({ model }) => model === null)
      .map((entry) => {
        const before = trashed.find(({ id }) => id === entry.id)?.collection ?? null;
        const isAway = entry.collection === null && before !== null && !isLive(before);
        return { ...buriedAs(known, entry), collection: isAway ? before : entry.collection };
      }),
  };
}

type Starred = { collection: string | null; fans?: string[] };
const fansIn = (before: Starred | undefined, now: Starred, { people }: Stored) =>
  people?.flatMap(({ name, grants }) => {
    const isKnown = roleIn(grants, now.collection) !== null;
    return (isKnown ? now : before)?.fans?.includes(name) ? [name] : [];
  });

function setsIn(world: World, stored: Stored) {
  const { sets, setTrash = [] } = stored;
  if (!sets) return {};
  const [kept, trashed] = [world.sets ?? [], world.trashedSets ?? []];
  const known = [...trashed, ...kept.filter((one) => !twinOf(one, sets, kept))];
  return {
    sets: sets.map(({ role: _role, ...set }) => {
      const before = twinOf(set, kept, sets) ?? twinOf(set, trashed, sets);
      return { ...set, fans: fansIn(before, set, stored) };
    }),
    trashedSets: setTrash.map(({ id, name, collection }): MultipartSet => {
      const unread = { description: "", tags: [], collection, favorite: false };
      const before = twinOf({ id, name }, known, setTrash);
      return { cover: null, parts: [], ...unread, ...before, id, name };
    }),
  };
}

/** The world that is stored now, with what only the user's history can tell about Trash. */
export function adopt(world: World, stored: Stored): World {
  const { pairs, lost } = pairModels(world.models, stored.models);
  const known = ({ id, kept }: StoredModel) => {
    if (!kept) return kept;
    const before = pairs.find(({ found }) => found.id === id)?.expected.kept;
    const trashedFiles = kept.trashedFiles.map(
      (file) => before?.trashedFiles.find(({ name }) => name === file.name) ?? file,
    );
    const noted = (before?.marks ?? []).filter(
      ({ sha256 }) =>
        trashedFiles.some((file) => file.sha256 === sha256) &&
        !kept.marks.some((one) => one.sha256 === sha256),
    );
    return { ...kept, marks: [...kept.marks, ...noted], trashedFiles };
  };
  const contentsOf = (id: number, name: string): Trashed => {
    const same = [...world.trash, ...lost.map((contents) => ({ ...contents, contents }))];
    const entry =
      same.find((trashed) => trashed.id === id) ?? same.find((trashed) => trashed.name === name);
    return { id, name, contents: entry?.contents ? { ...entry.contents, id } : null };
  };
  const remembered = world.trashedCollections.filter(
    ({ collection }) => !stored.collections.some(({ path }) => path === collection),
  );
  const unknown = minus(stored.trashedCollections, listedInTrash(remembered), sameText);
  return {
    models: stored.models.map((model) => {
      const before = pairs.find(({ found }) => found === model)?.expected;
      return {
        ...modelOf(model),
        kept: known(model),
        fans: fansIn(before, model, stored),
        papers: papersIn(before, model.id, stored),
      };
    }),
    trash: stored.trash.map(({ id, name }) => contentsOf(id, name)),
    purged: world.purged,
    collections: stored.collections.map(({ path }) => path),
    trashedCollections: [
      ...remembered,
      ...unknown.map((collection) => ({ collection, paths: [collection] })),
    ],
    orders: [],
    about: aboutIn(stored),
    views: stored.views,
    printed: world.printed,
    ...filedIn(world, stored),
    ...setsIn(world, stored),
    people: stored.people?.map(({ name, grants, views }) => ({ name, grants, views })),
    person: world.person,
  };
}
