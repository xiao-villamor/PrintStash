export type Artifact = { name: string; sha256: string };

export type Details = {
  name: string;
  description: string;
  tags: string[];
  collection: string | null;
  favorite: boolean;
};

export type Model = Details & { id: number | null; files: Artifact[] };

/** A Model in Trash. `contents` is null when it was there before the observer looked. */
export type Trashed = { id: number | null; name: string; contents: Model | null };

/** Collections deleted in one action. They come back together. */
export type TrashedCollection = { collection: string; paths: string[] };

export type Order = { sha256: string; start: boolean };

/** What the user has reason to believe exists. Collections are paths of names, `Parts/Gears`. */
export type World = {
  models: Model[];
  trash: Trashed[];
  purged: string[];
  collections: string[];
  trashedCollections: TrashedCollection[];
  orders: Order[];
};

/** What the user asked for, in the names the user sees. Plain data, so a journey can be stored. */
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
  | { do: "delete"; models: string[] }
  | { do: "restore"; models: string[] }
  | { do: "purge"; models: string[] }
  | { do: "print"; order: Order };

/** The user could not have done this, because what it needs does not exist. */
export class Impossible extends Error {}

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

const isMesh = ({ name }: Artifact) => /\.(?:stl|3mf|obj|step|stp)$/i.test(name);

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
  return { ...world, models: [...world.models, { ...details, id: null, files }] };
}

function change(world: World, name: string, edit: (model: Model) => Model): World {
  const chosen = only(world.models, name, "the Library");
  return {
    ...world,
    models: world.models.map((model) => (model === chosen ? edit(model) : model)),
  };
}

function renameCollection(world: World, collection: string, to: string): World {
  known(world.collections, collection);
  const target = [...collection.split("/").slice(0, -1), to].join("/");
  const moved = (path: string) =>
    within(path, collection) ? target + path.slice(collection.length) : path;
  return {
    ...world,
    collections: world.collections.map(moved),
    models: world.models.map((model) =>
      model.collection === null ? model : { ...model, collection: moved(model.collection) },
    ),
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
  return {
    ...rest,
    trash: detached,
    collections: world.collections.filter((path) => !removed.includes(path)),
    trashedCollections: [...world.trashedCollections, { collection, paths: removed }],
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
      const more = { ...holder, files: [...holder.files, ...copies] };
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
  const own = { ...intent.details, id: null, files: intent.files };
  return [...copied, { ...world, models: [...world.models, own] }];
}

/** The world after an intent is carried out in full. */
export function apply(world: World, intent: Intent): World {
  switch (intent.do) {
    case "look":
      return world;
    case "create-collection":
      return { ...world, collections: [...world.collections, intent.collection] };
    case "rename-collection":
      return renameCollection(world, intent.collection, intent.to);
    case "delete-collection":
      return deleteCollection(world, intent.collection);
    case "restore-collection":
    case "purge-collection": {
      const chosen = world.trashedCollections.find(
        ({ collection }) => collection === intent.collection,
      );
      if (!chosen) throw new Impossible(`No collection ${intent.collection} in Trash`);
      const back = intent.do === "restore-collection" ? chosen.paths : [];
      return {
        ...world,
        collections: [...world.collections, ...back],
        trashedCollections: world.trashedCollections.filter((entry) => entry !== chosen),
      };
    }
    case "add-model":
      return addModel(world, intent.details, intent.files);
    case "add-file":
      return change(world, intent.model, (model) => ({
        ...model,
        files: [...model.files, intent.file],
      }));
    case "remove-file":
      return change(world, intent.model, (model) => {
        const files = model.files.filter(({ sha256 }) => sha256 !== intent.sha256);
        if (files.length === model.files.length)
          throw new Impossible(`No such file in ${model.name}`);
        return { ...model, files };
      });
    case "edit":
      return intent.models.reduce(
        (edited, name) => change(edited, name, (model) => ({ ...model, ...intent.set })),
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
        ...world,
        trash: world.trash.filter((entry) => !gone.includes(entry)),
        purged: [...world.purged, ...intent.models],
      };
    }
    case "print":
      return { ...world, orders: [...world.orders, intent.order] };
  }
}

/**
 * How an action ended for the user. `doubtful` is one that looked done on a page that may have
 * been out of date: the product may refuse it, but then it must say so.
 */
export type Outcome = "done" | "doubtful" | "refused" | "lost";

/** One recorded action. Keep it to record a retry of the same action. */
export type Action = { readonly intent: Intent };

/** A world the user could be in, and the lost actions that took effect in it. */
export type Candidate = { world: World; landed: ReadonlySet<Action> };

/**
 * Every world that can follow an action.
 *
 * A lost response leaves two: the action took effect, or it did not. Repeating an action
 * that had taken effect must not do it twice.
 */
export function advance(candidates: Candidate[], action: Action, outcome: Outcome): Candidate[] {
  const next = candidates.flatMap((candidate) => {
    if (candidate.landed.has(action)) return [candidate];
    let after: Candidate[] = [];
    try {
      const open = outcome === "lost" || outcome === "doubtful";
      const landed = open ? new Set([...candidate.landed, action]) : candidate.landed;
      after = results(candidate.world, action.intent).map((world) => ({ world, landed }));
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
