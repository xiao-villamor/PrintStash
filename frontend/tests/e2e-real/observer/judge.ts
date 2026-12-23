import {
  isGcode,
  type About,
  type Action,
  type Mark,
  type Model,
  type Order,
  type Trashed,
  type TrashedCollection,
  type World,
} from "./world.ts";
import {
  adoptWorkshop,
  compareWorkshop,
  owedByWorkshop,
  endedWell,
  type StoredWorkshop,
} from "./workshop-judge.ts";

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
] as const;
export type Kind = (typeof KINDS)[number];

export type Discrepancy = { kind: Kind; subject: string; expected: string; found: string };

export type StoredModel = Model & { id: number; gcodes: number; fileIds: number[] };
export type StoredCollection = {
  id: number;
  path: string;
  address: string;
  description?: string;
  tags?: string[];
};

/** A print that was started and has ended well, and the file in the Library that it is of. */
export type Finished = { id: number; fileId: number };

/**
 * What the public API holds. A collection has a `path` of names and its product `address`. Its
 * description and tags are judged only where they were read, and so are the saved `views`. The
 * prints that are `finished` are read where no `workshop` holds them.
 */
export type Stored = {
  models: StoredModel[];
  trash: { id: number; name: string }[];
  collections: StoredCollection[];
  trashedCollections: string[];
  views?: string[];
  finished?: Finished[];
  workshop?: StoredWorkshop;
};

/**
 * One list a page shows, such as its Model cards. It is incomplete when the page says it
 * holds more than it lists, and then only what is listed can be judged. It is `passing` when the
 * page need not show it again once it is loaded again.
 */
export type Fact = { name: string; values: string[]; complete: boolean; passing?: true };
/**
 * What a page shows. `deep` is whether the Library says that it includes the Models of
 * subfolders. `absent` names the facts that a drawn page of this address has, and this one lacks.
 * The page of a printer that says it is out of reach is `away`.
 */
export type Shown = {
  address: string;
  facts: Fact[];
  absent: string[];
  alerts: string[];
  deep: boolean;
  away?: boolean;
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

const say = (values: string[]) => (values.length ? values.toSorted().join(", ") : "nothing");
const quote = (value: string | null) => (value === null ? "none" : JSON.stringify(value));
const short = (sha256: string) => sha256.slice(0, 12);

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

function detailsOf(expected: Model, found: StoredModel): Discrepancy[] {
  const read = (model: Model) => ({
    name: quote(model.name),
    description: quote(model.description),
    tags: say(model.tags),
    collection: quote(model.collection),
    favorite: String(model.favorite),
  });
  const before = read(expected);
  const now = read(found);
  const fields = ["name", "description", "tags", "collection", "favorite"] as const;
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
    const isSame = a.file === undefined || b.file === undefined || a.file === b.file;
    return isSame && a.sha256 === b.sha256 && JSON.stringify(before) === JSON.stringify(now);
  };
  const surplus = minus(held, marks, (a, b) => same(b, a));
  const wrong = minus(marks, held, same).flatMap((one) => {
    const now =
      surplus.find(({ file }) => file !== undefined && file === one.file) ??
      surplus.find(({ sha256 }) => sha256 === one.sha256);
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

function finishedNow(world: World, { finished = [], models }: Stored) {
  const open = [...(world.printed ?? [])];
  const marks = models.flatMap(({ kept }) => kept?.marks ?? []);
  const files = finished.flatMap(({ id, fileId }) => {
    const mark = marks.find(({ file }) => file === fileId);
    const at = mark ? open.indexOf(mark.sha256) : -1;
    if (at < 0 || world.finished?.includes(id)) return [];
    open.splice(at, 1);
    return [fileId];
  });
  return { files, open };
}

const printedWell = (world: World, stored: Stored): number[] =>
  world.workshop && stored.workshop
    ? endedWell(world.workshop, stored.workshop)
    : finishedNow(world, stored).files;

function afterPrinting(model: Model, { kept: now }: StoredModel, printed: number[]): Model {
  if (!model.kept) return model;
  const marks = printed.reduce((known, id) => {
    const found = now?.marks.find(({ file }) => file === id);
    const own =
      known.find(({ file }) => file === id) ??
      known.find(({ file, sha256 }) => file === undefined && sha256 === found?.sha256);
    return known.map((one) =>
      one === own && UNJUDGED.has(one.status) ? { ...one, status: "known_good" } : one,
    );
  }, model.kept.marks);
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
  const printed = printedWell(world, stored);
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
      ...keptOf(afterPrinting(expected, found, printed), found),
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
  return about.flatMap(({ collection, description, tags }) => {
    const found = collections.find(({ path }) => path === collection);
    if (found?.description === undefined || found.tags === undefined) return [];
    return [
      ...differs(
        `description of collection ${collection}`,
        quote(description),
        quote(found.description),
      ),
      ...differs(`tags of collection ${collection}`, say(tags), say(found.tags)),
    ];
  });
}

function viewsOf({ views: expected }: World, { views: found }: Stored): Discrepancy[] {
  if (!expected || !found) return [];
  return [
    ...minus(expected, found, sameText).map((name) => ({
      kind: "missing" as const,
      subject: `saved view ${name}`,
      expected: "saved",
      found: "nowhere",
    })),
    ...minus(found, expected, sameText).map((name) => ({
      kind: expected.includes(name) ? ("duplicated" as const) : ("unexpected" as const),
      subject: `saved view ${name}`,
      expected: `${expected.length} saved views`,
      found: `${found.length} saved views`,
    })),
  ];
}

/** Everything the store has wrong about one world. */
export function compareStored(world: World, stored: Stored): Discrepancy[] {
  return [
    ...modelsOf(world, stored),
    ...trashOf(world, stored),
    ...collectionsOf(world, stored),
    ...aboutOf(world, stored),
    ...viewsOf(world, stored),
    ...compareWorkshop(world.workshop, stored.workshop, stored.models),
  ];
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

type Scope = { models: StoredModel[]; folders: StoredCollection[] };

const NEUTRAL = new Set(["type", "sort", "c", "cid"]);

function scopeOf(url: URL, deep: boolean, { models, collections }: Stored): Scope | null {
  const parent = url.searchParams.get("c");
  const at = collections.find(({ address }) => address === parent);
  if (parent !== null && !at) return null;
  const inside = at ? `${at.path}/` : "";
  return {
    models: models.filter(
      ({ collection }) =>
        collection === (at?.path ?? null) ||
        (deep && (collection === null ? !at : collection.startsWith(inside))),
    ),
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

function branchesOf({ pathname, searchParams }: URL, { models, collections }: Stored) {
  const branches = (held: StoredModel[], paths: string[]) => {
    const folders = [...new Set(paths.map((path) => path.split("/")[0]))];
    const loose = names(held.filter(({ collection }) => collection === null));
    return { tree: [...folders, ...loose], "folder tree": folders };
  };
  const all = branches(
    models,
    collections.map(({ path }) => path),
  );
  const narrowed = FILTERS_OF_SIDEBAR.filter((key) => pathname === "/" && searchParams.has(key));
  const starred = models.filter(({ favorite }) => favorite);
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
    ...owedOfCollection(url, stored),
  ]);
  const plain =
    [...url.searchParams.keys()].every((key) => NEUTRAL.has(key)) &&
    (url.searchParams.get("type") ?? "all") === "all";
  const scope = plain ? scopeOf(url, deep, stored) : null;
  const models = scope?.models ?? stored.models;
  const folders = leaves(scope?.folders ?? stored.collections);
  owed.set("cards", { may: names(models), must: scope ? names(models) : [] });
  owed.set("folders", { may: folders, must: scope ? folders : [] });
  if (scope) {
    const counts = scope.folders.map(({ path }) => {
      const inside = stored.models.filter(({ collection }) =>
        `${collection}/`.startsWith(`${path}/`),
      );
      return `${leaf(path)} ${inside.length}`;
    });
    owed.set("folder counts", exactly(counts));
    owed.set("total", exactly([String(models.length)]));
  }
  if (stored.workshop)
    for (const [name, values] of owedByWorkshop(address, stored.workshop))
      owed.set(name, exactly(values));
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
  return shown.facts.flatMap(({ name, values, complete, passing }) => {
    if (passing) return [];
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

const RESOURCE = /^\/api\/v1\/((?:models|files|collections)\/\d+)(?=[/?]|$)/;

const PRINTER = /^\/api\/v1\/(printers\/\d+)\//;

/** The name the user knows a resource by, and the resource that stays the same if it is renamed. */
export type Seen = Map<string, SeenAs>;
type SeenAs = { name: string; identity: string };

/**
 * What the public API and the pages can be asked for. A page of the Library is named by the
 * address of its collection.
 */
export function seenIn({ models, collections }: Stored): Seen {
  const own = (resource: string, name: string): [string, SeenAs] => [
    resource,
    { name, identity: resource },
  ];
  return new Map([
    ...models.flatMap(({ id, name, fileIds }) => [
      own(`models/${id}`, name),
      ...fileIds.map((file) => own(`files/${file}`, name)),
    ]),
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
 * A printer in `offline` cannot be asked for anything, so the page need not tell each read of it
 * that failed, if it shows that the printer is out of reach.
 *
 * The product answers 409 when what a page may see changed while its thumbnails were read, and
 * the page must then read the Library's list again.
 */
export function compareProblems(
  problems: Problem[],
  notices: string[],
  { address, alerts, away }: Shown,
  {
    gone,
    troubled,
    taken = [],
    offline = [],
  }: { gone: Map<string, string>; troubled: boolean; taken?: string[]; offline?: string[] },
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
    const [, printer = ""] = PRINTER.exec(problem.address) ?? [];
    const isShown = away === true && here === printer;
    if (isShown && problem.method === "GET" && offline.includes(printer)) return [];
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
  files,
  kept,
}: StoredModel): Model => ({
  id,
  name,
  description,
  tags,
  collection,
  favorite,
  files,
  kept,
});

const aboutIn = ({ collections }: Stored): About[] =>
  collections.flatMap(({ path, description, tags }) =>
    description === undefined || tags === undefined
      ? []
      : [{ collection: path, description, tags }],
  );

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
    models: stored.models.map((model) => ({ ...modelOf(model), kept: known(model) })),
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
    printed: finishedNow(world, stored).open,
    finished: stored.finished?.map(({ id }) => id),
    workshop: adoptWorkshop(world.workshop, stored.workshop, stored.models),
  };
}
