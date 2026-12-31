import type { Stored, StoredPerson } from "./judge.ts";
import type { Grant, Person, Role, World } from "./world.ts";

/** What somebody may do in a collection, each more than the one before. */
export const ROLES: Role[] = ["view", "edit", "admin"];

/** Whether a role is enough for what needs another. */
export const allows = (role: Role | null, needed: Role): boolean =>
  role !== null && ROLES.indexOf(role) >= ROLES.indexOf(needed);

/** The best role that some grants give in a collection. Nothing gives one outside of them. */
export function roleIn(grants: Grant[], collection: string | null): Role | null {
  if (collection === null) return null;
  return grants
    .filter(
      (grant) =>
        grant.collection === collection ||
        (grant.deep && collection.startsWith(`${grant.collection}/`)),
    )
    .reduce<Role | null>((best, { role }) => (allows(best, role) ? best : role), null);
}

function named<Entry extends { name: string }>(people: Entry[] = [], name: string): Entry {
  const found = people.find((person) => person.name === name);
  if (!found) throw new Error(`Nobody is called ${name}`);
  return found;
}

/** The person at the browser, or null for an administrator, who may do everything. */
export const personIn = ({ person = null, people }: World): Person | null =>
  person === null ? null : named(people, person);

/**
 * What the person at the browser knows of a world. The paths are whole, so a collection in one
 * that they may not see is left out: no page of theirs leads to it by that path.
 */
export function worldFor(world: World): World {
  const person = personIn(world);
  if (!person) return world;
  const sees = (collection: string | null) => roleIn(person.grants, collection) !== null;
  const own = <Entry extends { fans?: string[] }>(entry: Entry) => ({
    ...entry,
    favorite: entry.fans?.includes(person.name) ?? false,
  });
  return {
    ...world,
    models: world.models.filter(({ collection }) => sees(collection)).map(own),
    trash: world.trash.filter(({ contents }) => contents && sees(contents.collection)),
    collections: world.collections.filter((path) =>
      path.split("/").every((_name, at, names) => sees(names.slice(0, at + 1).join("/"))),
    ),
    trashedCollections: [],
    documents: world.documents?.filter(({ collection }) => sees(collection)),
    trashedDocuments: [],
    sets: world.sets?.filter(({ collection }) => sees(collection)).map(own),
    trashedSets: [],
    views: person.views,
    workshop: undefined,
  };
}

/** What is stored of what a person may see, by its whole paths. */
export function withinReach(stored: Stored, name: string | null): Stored {
  if (name === null) return stored;
  const person: StoredPerson = named(stored.people, name);
  const role = (collection: string | null) => roleIn(person.grants, collection);
  const given = <Entry extends { collection: string | null; fans?: string[] }>(entry: Entry) => {
    const own = role(entry.collection);
    const favorite = entry.fans?.includes(name) ?? false;
    return own ? [{ ...entry, favorite, role: own }] : [];
  };
  return {
    ...stored,
    models: stored.models.flatMap(given),
    sets: stored.sets?.flatMap(given),
    setTrash: stored.setTrash?.filter(({ collection }) => role(collection)),
    trash: stored.trash.filter(({ collection = null }) => role(collection)),
    collections: stored.collections.flatMap((entry) => {
      const own = role(entry.path);
      return own ? [{ ...entry, role: own }] : [];
    }),
    trashedCollections: person.trashedCollections,
    views: person.views,
    documents: stored.documents?.flatMap((entry) => {
      const holder = stored.models.find(({ id }) => id === entry.model);
      const own = role(holder ? holder.collection : entry.collection);
      return own ? [{ ...entry, role: own }] : [];
    }),
    workshop: undefined,
    seenBy: name,
  };
}

/**
 * What the pages must show to a person. A collection in one that they may not see stands at the
 * top, so its path begins there.
 */
export function storedFor(stored: Stored, name: string | null): Stored {
  if (name === null) return stored;
  const own = withinReach(stored, name);
  const seen = new Set(own.collections.map(({ path }) => path));
  const shown = (path: string): string => {
    const names = path.split("/");
    const from = names.findLastIndex((_name, at) => !seen.has(names.slice(0, at + 1).join("/")));
    return names.slice(from + 1).join("/");
  };
  const placed = <Entry extends { collection: string | null }>(entry: Entry) => ({
    ...entry,
    collection: entry.collection === null ? null : shown(entry.collection),
  });
  return {
    ...own,
    models: own.models.map(placed),
    collections: own.collections.map((entry) => ({ ...entry, path: shown(entry.path) })),
    documents: own.documents?.map(placed),
    sets: own.sets?.map(placed),
  };
}
