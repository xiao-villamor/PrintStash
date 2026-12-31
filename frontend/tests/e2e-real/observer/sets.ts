import { Impossible } from "./impossible.ts";
import type { World } from "./world.ts";

/** A part of a multipart set: how many of it an object needs, and the Models that it can be. */
export type Part = { name: string; quantity: number; choices: number[] };

/**
 * A multipart set, which refers to Models by their identity and owns none of them. `cover` is
 * the SHA-256 of an uploaded picture as the product keeps it, null without one, and `new` until
 * the observer has read what the product made of it. `favorite` and `fans` are as in a Model.
 */
export type MultipartSet = {
  id: number | null;
  name: string;
  description: string;
  tags: string[];
  collection: string | null;
  favorite: boolean;
  fans?: string[];
  cover: string | null;
  parts: Part[];
};

/** What a user changes in the parts of a set. A part is known by its name, a Model by its own. */
export type Composition =
  | { add: string; to: null; name: string }
  | { add: string; to: string }
  | { remove: string }
  | { raise: string }
  | { count: string; quantity: number };

type Editable = Partial<Omit<MultipartSet, "id" | "fans" | "parts">>;

/** What a user asks of a multipart set. */
export type SetIntent =
  | { do: "add-set"; set: string; collection: string | null; description: string; models: string[] }
  | { do: "edit-set"; set: string; to: Editable }
  | { do: "tag-set"; set: string; tag: string }
  | { do: "compose-set"; set: string; change: Composition }
  | { do: "trash-set"; set: string }
  | { do: "restore-set"; set: string }
  | { do: "purge-set"; set: string };

type Sets = { kept: MultipartSet[]; trashed: MultipartSet[] };

function only(sets: MultipartSet[], name: string): MultipartSet {
  const found = sets.filter((one) => one.name === name);
  if (found.length !== 1) throw new Impossible(`${found.length} multipart sets named ${name}`);
  return found[0];
}

function identityOf({ models }: World, name: string): number {
  const found = models.filter((model) => model.name === name);
  if (found.length !== 1 || found[0].id === null)
    throw new Impossible(`${name} is no Model that a set can refer to`);
  return found[0].id;
}

function composed(world: World, { parts }: MultipartSet, change: Composition): Part[] {
  const at = (name: string) => {
    const found = parts.findIndex((part) => part.name === name);
    if (found < 0) throw new Impossible(`No part ${name}`);
    return found;
  };
  if ("add" in change) {
    const model = identityOf(world, change.add);
    if (parts.some(({ choices }) => choices.includes(model)))
      throw new Impossible(`${change.add} is in the set already`);
    if (change.to === null) return [...parts, { name: change.name, quantity: 1, choices: [model] }];
    const chosen = at(change.to);
    return parts.with(chosen, { ...parts[chosen], choices: [...parts[chosen].choices, model] });
  }
  if ("remove" in change) return parts.toSpliced(at(change.remove), 1);
  if ("count" in change) {
    const chosen = at(change.count);
    return parts.with(chosen, { ...parts[chosen], quantity: change.quantity });
  }
  const chosen = at(change.raise);
  if (chosen === 0) throw new Impossible(`${change.raise} is the first part`);
  return parts.with(chosen - 1, parts[chosen]).with(chosen, parts[chosen - 1]);
}

function edited(set: MultipartSet, { favorite, ...to }: Editable, by: string | null) {
  const changed = { ...set, ...to };
  if (favorite === undefined) return changed;
  if (by === null) return { ...changed, favorite };
  const others = (set.fans ?? []).filter((name) => name !== by);
  return { ...changed, fans: favorite ? [...others, by] : others };
}

function changed(world: World, { kept, trashed }: Sets, intent: SetIntent): Sets {
  if (intent.do === "add-set") {
    const { set: name, collection, description } = intent;
    const parts = intent.models.map((model) => ({
      name: model,
      quantity: 1,
      choices: [identityOf(world, model)],
    }));
    const details = { description, tags: [], collection, favorite: false, cover: null };
    return { kept: [...kept, { id: null, name, ...details, parts }], trashed };
  }
  if (intent.do === "restore-set" || intent.do === "purge-set") {
    const chosen = only(trashed, intent.set);
    return {
      kept: intent.do === "restore-set" ? [...kept, chosen] : kept,
      trashed: trashed.filter((one) => one !== chosen),
    };
  }
  const chosen = only(kept, intent.set);
  if (intent.do === "trash-set")
    return { kept: kept.filter((one) => one !== chosen), trashed: [...trashed, chosen] };
  const now =
    intent.do === "edit-set"
      ? edited(chosen, intent.to, world.person ?? null)
      : intent.do === "tag-set"
        ? { ...chosen, tags: [...chosen.tags.filter((tag) => tag !== intent.tag), intent.tag] }
        : { ...chosen, parts: composed(world, chosen, intent.change) };
  return { kept: kept.map((one) => (one === chosen ? now : one)), trashed };
}

/** The world after a user changed a multipart set. */
export function applyToSets(world: World, intent: SetIntent): World {
  const { sets = [], trashedSets = [] } = world;
  const after = changed(world, { kept: sets, trashed: trashedSets }, intent);
  return { ...world, sets: after.kept, trashedSets: after.trashed };
}

/** The world with something done to every multipart set, also to those in Trash. */
export const withEachSet = (world: World, edit: (set: MultipartSet) => MultipartSet): World => ({
  ...world,
  sets: world.sets?.map(edit),
  trashedSets: world.trashedSets?.map(edit),
});

/** A set without Models that are deleted for good, and without the parts that have none left. */
export const withoutModels =
  (gone: (number | null)[]) =>
  (set: MultipartSet): MultipartSet => ({
    ...set,
    parts: set.parts.flatMap((part) => {
      const choices = part.choices.filter((id) => !gone.includes(id));
      return choices.length ? [{ ...part, choices }] : [];
    }),
  });
