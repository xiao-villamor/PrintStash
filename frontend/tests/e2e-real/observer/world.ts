import { Impossible } from "./impossible.ts";
import {
  applyToSets,
  withEachSet,
  withoutModels,
  type MultipartSet,
  type SetIntent,
} from "./sets.ts";
import {
  isAboutPrinting,
  isInVain,
  mayBeInVain,
  NotLikeThat,
  worked,
  type Workshop,
  type WorkshopIntent,
} from "./workshop.ts";

export type Artifact = { name: string; sha256: string };

/**
 * What a user changes in a Model. `cover` is the picture that somebody chose: the SHA-256 of what
 * the product keeps of it, null without one, and `new` until the observer has read that.
 */
export type Details = {
  name: string;
  description: string;
  tags: string[];
  collection: string | null;
  favorite: boolean;
  cover?: string | null;
};

/**
 * What the user noted on a file. `recommended` is null when the product has to choose. `file` is
 * the id of the file, once it is known: the same bytes may be stored more than once.
 */
export type Mark = {
  file?: number;
  sha256: string;
  label: string;
  status: string;
  notes: string;
  tags: string[];
  recommended: boolean | null;
};
/** A file in the trash of its Model. `sha256` is null if it was there before the observer looked. */
export type TrashedFile = { name: string; sha256: string | null };
/** What a Model holds besides its details: its source, notes on files, and files in its trash. */
export type Kept = { source: string; marks: Mark[]; trashedFiles: TrashedFile[] };

/**
 * A document, which holds a `text` that somebody wrote or the bytes of a file, known by their
 * SHA-256. What was in Trash before the observer looked is `unknown`. `id` is null while only its
 * name is known.
 */
export type Written = { name: string; holds: "text" | "file" | "unknown"; content: string };
export type Doc = Written & { id: number | null };
/** Where a document is kept: in a collection, at the root, or with a Model that it goes with. */
export type Shelf = { collection: string | null } | { model: string };
/** The documents of a Model, and those of them that are in Trash. */
export type Papers = { kept: Doc[]; trashed: Doc[] };
/** A document that is not with a Model. */
export type Filed = Doc & { collection: string | null };

/**
 * A Model. Without `kept`, that is not known yet, and nothing is said about it. `favorite` is what
 * the administrator chose, and `fans` are the other people who did.
 */
export type Model = Details & {
  id: number | null;
  files: Artifact[];
  kept?: Kept;
  fans?: string[];
  papers?: Papers;
};

/** The description and tags of a collection, and the picture that somebody gave it. */
export type About = {
  collection: string;
  description: string;
  tags: string[];
  cover?: string | null;
};

/** A Model in Trash. `contents` is null when it was there before the observer looked. */
export type Trashed = { id: number | null; name: string; contents: Model | null };

export type Role = "view" | "edit" | "admin";

/** What somebody may do in a collection, and in all that is in it if the grant is `deep`. */
export type Grant = { collection: string; role: Role; deep: boolean };

/** Somebody who may do only what was granted to them, and the views that they saved. */
export type Person = { name: string; grants: Grant[]; views: string[] };

/** Collections deleted in one action. They come back together, with what was granted in them. */
export type TrashedCollection = {
  collection: string;
  paths: string[];
  about?: About[];
  grants?: (Grant & { person: string })[];
};

export type Order = { sha256: string; start: boolean };

/**
 * What the user has reason to believe exists. Collections are paths of names, `Parts/Gears`, and
 * `about` says what is known of some of them. `views` are the names of what the user saved.
 * `printed` are the files that a printer was told to print, until such a print has ended well, and
 * `finished` the prints whose good end is known. The `workshop` is there only in an installation
 * that has printers of the bench, and holds its own prints. `people` are those who are not
 * administrators, and `person` is the one of them who is at the browser, or null. `documents` are
 * those that no Model keeps, and `sets` are the multipart sets.
 */
export type World = {
  models: Model[];
  trash: Trashed[];
  purged: string[];
  collections: string[];
  trashedCollections: TrashedCollection[];
  orders: Order[];
  about?: About[];
  views?: string[];
  printed?: string[];
  finished?: number[];
  workshop?: Workshop;
  people?: Person[];
  person?: string | null;
  documents?: Filed[];
  trashedDocuments?: Filed[];
  sets?: MultipartSet[];
  trashedSets?: MultipartSet[];
};

/**
 * What the user asked for, in the names the user sees. Plain data, so a journey can be stored.
 * `all` is one action on several things that the product changes one after another.
 */
export type Intent =
  | { do: "look" }
  | { do: "create-collection"; collection: string }
  | { do: "rename-collection"; collection: string; to: string }
  | { do: "delete-collection"; collection: string }
  | { do: "restore-collection"; collection: string }
  | { do: "purge-collection"; collection: string }
  | { do: "add-model"; details: Details; files: Artifact[] }
  | { do: "add-file"; model: string; file: Artifact }
  | { do: "remove-file"; model: string; sha256: string }
  | { do: "edit"; models: string[]; set: Partial<Details> }
  | { do: "tag"; models: string[]; add: string[]; remove: string[] }
  | { do: "link-source"; model: string; source: string }
  | { do: "mark"; model: string; sha256: string; set: Partial<Omit<Mark, "sha256">> }
  | { do: "label-files"; model: string; files: string[]; label: string }
  | { do: "trash-file"; model: string; sha256: string }
  | { do: "restore-file"; model: string; sha256: string }
  | { do: "move-collection"; collection: string; to: string | null }
  | { do: "about-collection"; collection: string; set: Partial<Omit<About, "collection">> }
  | { do: "delete-tag"; tag: string }
  | { do: "save-view"; view: string }
  | { do: "rename-view"; view: string; to: string }
  | { do: "delete-view"; view: string }
  | { do: "come-in"; person: string | null }
  | { do: "grant"; person: string; grant: Grant }
  | { do: "grant-all"; person: string; role: Role }
  | { do: "withdraw"; person: string; collection: string }
  | { do: "add-document"; at: Shelf; document: Written }
  | { do: "edit-document"; at: Shelf; document: string; set: Partial<Written> }
  | { do: "trash-document"; at: Shelf; document: string }
  | { do: "restore-document"; at: Shelf; document: string }
  | { do: "purge-document"; at: Shelf; document: string }
  | SetIntent
  | { do: "all"; parts: Intent[] }
  | { do: "delete"; models: string[] }
  | { do: "restore"; models: string[] }
  | { do: "purge"; models: string[] }
  | { do: "print"; order: Order }
  | WorkshopIntent;

export { Impossible };

function printed(world: World, intent: WorkshopIntent): World[] {
  if (!world.workshop) throw new Impossible("There are no printers");
  try {
    return worked(world.workshop, intent, Date.now()).map((workshop) => ({ ...world, workshop }));
  } catch (error) {
    if (error instanceof NotLikeThat) throw new Impossible(error.message);
    throw error;
  }
}

const within = (path: string, collection: string) =>
  path === collection || path.startsWith(`${collection}/`);

function only<T extends { name: string }>(entries: T[], name: string, place: string): T {
  const found = entries.filter((entry) => entry.name === name);
  if (found.length !== 1) throw new Impossible(`${found.length} Models named ${name} in ${place}`);
  return found[0];
}

function known(list: string[], collection: string): string {
  if (!list.includes(collection)) throw new Impossible(`No collection ${collection}`);
  return collection;
}

/** Whether a file is sliced. A 3MF project may be, and then its name says so. */
export const isGcode = ({ name }: Pick<Artifact, "name">) =>
  /\.(?:gcode|gco|g|bgcode|gcode\.3mf)$/i.test(name);

const isMesh = (file: Artifact) => !isGcode(file) && /\.(?:stl|3mf|obj|step|stp)$/i.test(file.name);

function withFiles(model: Model, added: Artifact[], status = ""): Model {
  const files = [...model.files, ...added];
  if (!model.kept) return { ...model, files };
  const isChosen = model.kept.marks.some(({ recommended }) => recommended);
  const blank = (file: Artifact): Mark => ({
    sha256: file.sha256,
    label: "",
    status,
    notes: "",
    tags: [],
    recommended: !isChosen && isGcode(file) ? null : false,
  });
  return {
    ...model,
    files,
    kept: { ...model.kept, marks: [...model.kept.marks, ...added.map(blank)] },
  };
}

const newModel = (details: Details, files: Artifact[]): Model =>
  withFiles(
    { ...details, id: null, files: [], kept: { source: "", marks: [], trashedFiles: [] } },
    files,
  );

function toTrash(world: World, removed: Model[]): World {
  return {
    ...world,
    models: world.models.filter((model) => !removed.includes(model)),
    trash: [
      ...world.trash,
      ...removed.map((contents) => ({ id: contents.id, name: contents.name, contents })),
    ],
  };
}

function fromTrash(world: World, returned: Trashed[]): World {
  const models = returned.map(({ name, contents }) => {
    if (!contents) throw new Impossible(`${name} was in Trash before the observer looked`);
    const alive = world.collections.some((path) => path === contents.collection);
    return { ...contents, collection: alive ? contents.collection : null };
  });
  return {
    ...world,
    models: [...world.models, ...models],
    trash: world.trash.filter((entry) => !returned.includes(entry)),
  };
}

function addModel(world: World, details: Details, files: Artifact[]): World {
  if (details.collection !== null) known(world.collections, details.collection);
  const holds = (model: Model | null) =>
    files.some(({ sha256 }) => model?.files.some((file) => file.sha256 === sha256));
  const filed = (found: World): World => {
    const holders = found.models.filter(holds);
    const alone = holders.filter((model) => !model.files.some(isMesh));
    const matched = files.some(isMesh) || !alone.length ? holders : alone;
    const models = found.models.map((model) =>
      matched.includes(model)
        ? { ...model, collection: model.collection ?? details.collection }
        : model,
    );
    return { ...found, models };
  };
  if (world.models.some(holds)) return filed(world);
  const returned = world.trash.filter(({ contents }) => holds(contents));
  if (returned.length) return filed(fromTrash(world, returned));
  return { ...world, models: [...world.models, newModel(details, files)] };
}

function change(world: World, name: string, edit: (model: Model) => Model): World {
  const chosen = only(world.models, name, "the Library");
  return {
    ...world,
    models: world.models.map((model) => (model === chosen ? edit(model) : model)),
  };
}

function changeKept(world: World, name: string, edit: (kept: Kept, model: Model) => Kept): World {
  return change(world, name, (model) =>
    model.kept ? { ...model, kept: edit(model.kept, model) } : model,
  );
}

function without<File extends TrashedFile>(files: File[], sha256: string, place: string) {
  const at = files.findIndex((file) => file.sha256 === sha256);
  if (at < 0) throw new Impossible(`No such file in ${place}`);
  return { file: files[at], rest: files.toSpliced(at, 1) };
}

function mark(world: World, { model: name, sha256, set }: Extract<Intent, { do: "mark" }>): World {
  return changeKept(world, name, (kept) => ({
    ...kept,
    marks: kept.marks.map((one) => {
      if (one.sha256 === sha256) return { ...one, ...set };
      return set.recommended ? { ...one, recommended: false } : one;
    }),
  }));
}

function trashFile(world: World, name: string, sha256: string): World {
  return change(world, name, (model) => {
    const { file, rest } = without(model.files, sha256, model.name);
    if (!model.kept) return { ...model, files: rest };
    const trashedFiles = [...model.kept.trashedFiles, file];
    return { ...model, files: rest, kept: { ...model.kept, trashedFiles } };
  });
}

function restoreFile(world: World, name: string, sha256: string): World {
  return change(world, name, (model) => {
    if (!model.kept) throw new Impossible(`The trashed files of ${model.name} are not known`);
    const { file, rest } = without(model.kept.trashedFiles, sha256, `the trash of ${model.name}`);
    return {
      ...model,
      files: [...model.files, { name: file.name, sha256 }],
      kept: { ...model.kept, trashedFiles: rest },
    };
  });
}

function unmarked(kept: Kept, sha256: string): Kept {
  const gone = kept.marks.find((one) => one.sha256 === sha256);
  const left = kept.marks.filter((one) => one !== gone);
  const marks = gone?.recommended ? left.map((one) => ({ ...one, recommended: null })) : left;
  return { ...kept, marks };
}

function changePerson(world: World, name: string, edit: (person: Person) => Person): World {
  const { people = [] } = world;
  if (!people.some((person) => person.name === name)) throw new Impossible(`Nobody is ${name}`);
  return { ...world, people: people.map((one) => (one.name === name ? edit(one) : one)) };
}

function changeViews(world: World, edit: (views: string[]) => string[]): World {
  if (world.person)
    return changePerson(world, world.person, (one) => ({ ...one, views: edit(one.views) }));
  return { ...world, views: world.views && edit(world.views) };
}

function granted(world: World, name: string, grants: Grant[]): World {
  for (const { collection } of grants) known(world.collections, collection);
  const isNew = ({ collection }: Grant) => grants.some((one) => one.collection === collection);
  return changePerson(world, name, (person) => ({
    ...person,
    grants: [...person.grants.filter((one) => !isNew(one)), ...grants],
  }));
}

function withDetails(
  model: Model,
  { favorite, ...details }: Partial<Details>,
  by: string | null,
): Model {
  const changed = { ...model, ...details };
  if (favorite === undefined) return changed;
  if (by === null) return { ...changed, favorite };
  const others = (model.fans ?? []).filter((name) => name !== by);
  return { ...changed, fans: favorite ? [...others, by] : others };
}

function changePapers(world: World, at: Shelf, edit: (papers: Papers) => Papers): World {
  if ("model" in at)
    return change(world, at.model, (model) =>
      model.papers ? { ...model, papers: edit(model.papers) } : model,
    );
  const { documents = [], trashedDocuments = [] } = world;
  const { collection } = at;
  if (collection !== null) known(world.collections, collection);
  const isHere = (one: Filed) => one.collection === collection;
  const { kept, trashed } = edit({
    kept: documents.filter(isHere),
    trashed: trashedDocuments.filter(isHere),
  });
  const filed = (one: Doc): Filed => ({ ...one, collection });
  return {
    ...world,
    documents: [...documents.filter((one) => !isHere(one)), ...kept.map(filed)],
    trashedDocuments: [...trashedDocuments.filter((one) => !isHere(one)), ...trashed.map(filed)],
  };
}

function taken(documents: Doc[], name: string) {
  const document = only(documents, name, "the documents");
  return { document, rest: documents.filter((one) => one !== document) };
}

type OfDocument = Extract<Intent, { at: Shelf }>;

function applyToDocuments(world: World, intent: OfDocument): World {
  return changePapers(world, intent.at, ({ kept, trashed }) => {
    if (intent.do === "add-document")
      return { kept: [...kept, { ...intent.document, id: null }], trashed };
    if (intent.do === "edit-document") {
      const chosen = only(kept, intent.document, "the documents");
      return {
        kept: kept.map((one) => (one === chosen ? { ...one, ...intent.set } : one)),
        trashed,
      };
    }
    if (intent.do === "trash-document") {
      const { document, rest } = taken(kept, intent.document);
      return { kept: rest, trashed: [...trashed, document] };
    }
    const { document, rest } = taken(trashed, intent.document);
    return { kept: intent.do === "restore-document" ? [...kept, document] : kept, trashed: rest };
  });
}

function relocate(world: World, collection: string, target: string): World {
  known(world.collections, collection);
  if (target !== collection && within(target, collection))
    throw new Impossible(`${collection} cannot go into itself`);
  const moved = (path: string) =>
    within(path, collection) ? target + path.slice(collection.length) : path;
  const rehoused = <Held extends { collection: string | null }>(one: Held): Held =>
    one.collection === null ? one : { ...one, collection: moved(one.collection) };
  return {
    ...withEachSet(world, rehoused),
    collections: world.collections.map(moved),
    models: world.models.map(rehoused),
    trash: world.trash.map((entry) => ({
      ...entry,
      contents: entry.contents && rehoused(entry.contents),
    })),
    documents: world.documents?.map(rehoused),
    trashedDocuments: world.trashedDocuments?.map(rehoused),
    about: world.about?.map((one) => ({ ...one, collection: moved(one.collection) })),
    people: world.people?.map((person) => ({
      ...person,
      grants: person.grants.map((one) => ({ ...one, collection: moved(one.collection) })),
    })),
  };
}

function deleteCollection(world: World, collection: string): World {
  known(world.collections, collection);
  const inside = world.models.filter(
    (model) => model.collection !== null && within(model.collection, collection),
  );
  const { trash, ...rest } = toTrash(world, inside);
  const detached = trash.map((entry) =>
    entry.contents && inside.includes(entry.contents)
      ? { ...entry, contents: { ...entry.contents, collection: null } }
      : entry,
  );
  const removed = world.collections.filter((path) => within(path, collection));
  const isRemoved = (one: { collection: string | null }) =>
    one.collection !== null && removed.includes(one.collection);
  return {
    ...rest,
    trash: detached,
    documents: world.documents?.filter((one) => !isRemoved(one)),
    trashedDocuments: world.trashedDocuments && [
      ...world.trashedDocuments,
      ...(world.documents ?? []).filter(isRemoved).map((one) => ({ ...one, collection: null })),
    ],
    collections: world.collections.filter((path) => !removed.includes(path)),
    trashedCollections: [
      ...world.trashedCollections,
      {
        collection,
        paths: removed,
        about: world.about?.filter((one) => removed.includes(one.collection)),
        grants: world.people?.flatMap(({ name, grants }) =>
          grants.filter(isRemoved).map((grant) => ({ ...grant, person: name })),
        ),
      },
    ],
    about: world.about?.filter((one) => !removed.includes(one.collection)),
    people: world.people?.map((person) => ({
      ...person,
      grants: person.grants.filter((grant) => !isRemoved(grant)),
    })),
  };
}

function withoutTag(world: World, tag: string): World {
  const left = <Tagged extends { tags: string[] }>(one: Tagged): Tagged => ({
    ...one,
    tags: one.tags.filter((other) => other !== tag),
  });
  const untagged = (model: Model): Model => ({
    ...left(model),
    kept: model.kept && { ...model.kept, marks: model.kept.marks.map(left) },
  });
  return {
    ...withEachSet(world, left),
    models: world.models.map(untagged),
    trash: world.trash.map((entry) => ({
      ...entry,
      contents: entry.contents && untagged(entry.contents),
    })),
    about: world.about?.map(left),
    trashedCollections: world.trashedCollections.map((entry) => ({
      ...entry,
      about: entry.about?.map(left),
    })),
  };
}

/**
 * Every world that carrying out an intent in full can leave.
 *
 * Bytes that are already stored never make a second Model. Uploading them again on
 * purpose may or may not add one more file to the Model that holds them, and puts a Model
 * without a collection in the one that was asked for. A Model with a mesh
 * is known by its mesh alone, so G-code that only such Models hold may also begin a new one.
 */
export function results(world: World, intent: Intent): World[] {
  if (isAboutPrinting(intent)) return printed(world, intent);
  const after = apply(world, intent);
  if (intent.do !== "add-model") return [after];
  const known = new Set(
    [
      ...world.models.flatMap(({ files }) => files),
      ...world.trash.flatMap(({ contents }) => contents?.files ?? []),
    ].map(({ sha256 }) => sha256),
  );
  const again = intent.files.filter(({ sha256 }) => known.has(sha256));
  if (!again.length) return [after];
  const copied = after.models.reduce(
    (worlds, holder) => {
      const copies = again.filter(({ sha256 }) =>
        holder.files.some((file) => file.sha256 === sha256),
      );
      if (!copies.length) return worlds;
      const more = withFiles(holder, copies);
      const add = (one: World) => ({
        ...one,
        models: one.models.map((model) => (model === holder ? more : model)),
      });
      return [...worlds, ...worlds.map(add)];
    },
    [after],
  );
  const holders = [
    ...world.models,
    ...world.trash.flatMap(({ contents }) => contents ?? []),
  ].filter(({ files }) => files.some(({ sha256 }) => again.some((file) => file.sha256 === sha256)));
  if (intent.files.some(isMesh) || !holders.every(({ files }) => files.some(isMesh))) return copied;
  const own = newModel(intent.details, intent.files);
  return [...copied, { ...world, models: [...world.models, own] }];
}

/** The world after an intent is carried out in full. */
export function apply(world: World, intent: Intent): World {
  if (isAboutPrinting(intent)) return printed(world, intent)[0];
  switch (intent.do) {
    case "look":
      return world;
    case "create-collection":
      return { ...world, collections: [...world.collections, intent.collection] };
    case "rename-collection":
      return relocate(
        world,
        intent.collection,
        [...intent.collection.split("/").slice(0, -1), intent.to].join("/"),
      );
    case "move-collection": {
      const { collection, to } = intent;
      if (to !== null) known(world.collections, to);
      const name = collection.slice(collection.lastIndexOf("/") + 1);
      return relocate(world, collection, to === null ? name : `${to}/${name}`);
    }
    case "about-collection":
      known(world.collections, intent.collection);
      return {
        ...world,
        about: world.about?.map((one) =>
          one.collection === intent.collection ? { ...one, ...intent.set } : one,
        ),
      };
    case "delete-collection":
      return deleteCollection(world, intent.collection);
    case "restore-collection":
    case "purge-collection": {
      const chosen = world.trashedCollections.find(
        ({ collection }) => collection === intent.collection,
      );
      if (!chosen) throw new Impossible(`No collection ${intent.collection} in Trash`);
      const back = intent.do === "restore-collection" ? chosen.paths : [];
      const grantsOf = (name: string) =>
        (back.length ? (chosen.grants ?? []) : []).flatMap(({ person, ...grant }) =>
          person === name ? [grant] : [],
        );
      return {
        ...world,
        collections: [...world.collections, ...back],
        trashedCollections: world.trashedCollections.filter((entry) => entry !== chosen),
        about: world.about && [...world.about, ...(back.length ? (chosen.about ?? []) : [])],
        people: world.people?.map((person) => ({
          ...person,
          grants: [...person.grants, ...grantsOf(person.name)],
        })),
      };
    }
    case "add-model":
      return addModel(world, intent.details, intent.files);
    case "add-file":
      return change(world, intent.model, (model) => withFiles(model, [intent.file], "needs_test"));
    case "remove-file":
      return change(world, intent.model, (model) => {
        const files = model.files.filter(({ sha256 }) => sha256 !== intent.sha256);
        if (files.length === model.files.length)
          throw new Impossible(`No such file in ${model.name}`);
        const { kept } = model;
        return kept
          ? { ...model, files, kept: unmarked(kept, intent.sha256) }
          : { ...model, files };
      });
    case "trash-file":
      return trashFile(world, intent.model, intent.sha256);
    case "restore-file":
      return restoreFile(world, intent.model, intent.sha256);
    case "mark":
      return mark(world, intent);
    case "label-files":
      return intent.files.reduce(
        (labelled, sha256) =>
          mark(labelled, { do: "mark", model: intent.model, sha256, set: { label: intent.label } }),
        world,
      );
    case "link-source":
      return changeKept(world, intent.model, (kept) => ({ ...kept, source: intent.source }));
    case "tag":
      return intent.models.reduce(
        (edited, name) =>
          change(edited, name, (model) => {
            const left = model.tags.filter(
              (tag) => ![...intent.remove, ...intent.add].includes(tag),
            );
            return { ...model, tags: [...left, ...intent.add] };
          }),
        world,
      );
    case "delete-tag":
      return withoutTag(world, intent.tag);
    case "save-view":
      return changeViews(world, (views) => [...views, intent.view]);
    case "rename-view":
    case "delete-view": {
      const now = intent.do === "rename-view" ? [intent.to] : [];
      return changeViews(world, (views) => {
        if (!views.includes(intent.view)) throw new Impossible(`No view ${intent.view}`);
        return views.flatMap((name) => (name === intent.view ? now : [name]));
      });
    }
    case "come-in":
      if (intent.person === null) return { ...world, person: null };
      return { ...changePerson(world, intent.person, (one) => one), person: intent.person };
    case "grant":
      return granted(world, intent.person, [intent.grant]);
    case "grant-all": {
      const tops = world.collections.filter((path) => !path.includes("/"));
      const { person, role } = intent;
      return granted(
        world,
        person,
        tops.map((collection) => ({ collection, role, deep: true })),
      );
    }
    case "withdraw":
      return changePerson(world, intent.person, (person) => {
        const grants = person.grants.filter(({ collection }) => collection !== intent.collection);
        if (grants.length === person.grants.length)
          throw new Impossible(`${person.name} has nothing in ${intent.collection}`);
        return { ...person, grants };
      });
    case "add-document":
    case "edit-document":
    case "trash-document":
    case "restore-document":
    case "purge-document":
      return applyToDocuments(world, intent);
    case "add-set":
    case "edit-set":
    case "tag-set":
    case "compose-set":
    case "trash-set":
    case "restore-set":
    case "purge-set":
      return applyToSets(world, intent);
    case "all":
      return intent.parts.reduce(apply, world);
    case "edit":
      return intent.models.reduce(
        (edited, name) =>
          change(edited, name, (model) => withDetails(model, intent.set, world.person ?? null)),
        world,
      );
    case "delete":
      return toTrash(
        world,
        intent.models.map((name) => only(world.models, name, "the Library")),
      );
    case "restore":
      return fromTrash(
        world,
        intent.models.map((name) => only(world.trash, name, "Trash")),
      );
    case "purge": {
      const gone = intent.models.map((name) => only(world.trash, name, "Trash"));
      return {
        ...withEachSet(world, withoutModels(gone.map(({ id }) => id))),
        trash: world.trash.filter((entry) => !gone.includes(entry)),
        purged: [...world.purged, ...intent.models],
      };
    }
    case "print":
      return {
        ...world,
        orders: [...world.orders, intent.order],
        printed: [...(world.printed ?? []), ...(intent.order.start ? [intent.order.sha256] : [])],
      };
  }
}

/**
 * How an action ended for the user. `doubtful` is one that looked done on a page that may have
 * been out of date: the product may refuse it, but then it must say so.
 */
export type Outcome = "done" | "doubtful" | "refused" | "lost";

/** One recorded action. Keep it to record a retry of the same action. */
export type Action = { readonly intent: Intent };

/** A world the user could be in, and the uncertain actions that took effect in it. */
export type Candidate = { world: World; landed: ReadonlySet<Action> };

function ifPossible(world: World, part: Intent): World[] {
  try {
    return [apply(world, part)];
  } catch (error) {
    if (error instanceof Impossible) return [];
    throw error;
  }
}

function halfDone(world: World, { parts }: Extract<Intent, { do: "all" }>): World[] {
  const some = parts.reduce<World[]>(
    (worlds, part) => [...worlds, ...worlds.flatMap((one) => ifPossible(one, part))],
    [world],
  );
  return some.slice(1, -1);
}

/**
 * Every world that can follow an action.
 *
 * A lost response leaves two: the action took effect, or it did not. Repeating an action
 * that had taken effect must not do it twice. A printer may be asked for something in vain, and
 * then the action has not landed: PrintStash must tell its user so.
 */
export function advance(candidates: Candidate[], action: Action, outcome: Outcome): Candidate[] {
  const next = candidates.flatMap((candidate) => {
    if (candidate.landed.has(action)) return [candidate];
    let after: Candidate[] = [];
    try {
      const open = outcome === "lost" || outcome === "doubtful";
      const isUncertain = open || mayBeInVain(action.intent);
      const landed = isUncertain ? new Set([...candidate.landed, action]) : candidate.landed;
      const { workshop } = candidate.world;
      const isAskedInVain = (world: World) =>
        workshop !== undefined &&
        world.workshop !== undefined &&
        isInVain(action.intent, workshop, world.workshop);
      after = results(candidate.world, action.intent).map((world) => ({
        world,
        landed: isAskedInVain(world) ? candidate.landed : landed,
      }));
      if (open && action.intent.do === "all")
        after.push(
          ...halfDone(candidate.world, action.intent).map((world) => ({ ...candidate, world })),
        );
    } catch (error) {
      if (!(error instanceof Impossible)) throw error;
      if (outcome === "done" && candidates.length === 1) throw error;
    }
    const either = [candidate, ...after];
    return { done: after, doubtful: either, refused: [candidate], lost: either }[outcome];
  });
  if (!next.length) throw new Impossible(`Nothing the user did allows: ${action.intent.do}`);
  return next;
}
