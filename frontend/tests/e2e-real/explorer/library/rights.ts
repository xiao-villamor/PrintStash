import type { World } from "../../observer/world.ts";
import type { Need } from "../act.ts";
import { parentOf } from "../names.ts";
import type { LibraryStep } from "./steps.ts";

const edit = (...collections: (string | null)[]): Need[] =>
  collections.map((collection) => ({ collection, role: "edit" }));

const administer = (world: World, collections: string[]): Need[] =>
  world.collections
    .filter((path) => collections.some((top) => `${path}/`.startsWith(`${top}/`)))
    .map((collection) => ({ collection, role: "admin" }));

const parents = (collections: string[]): Need[] =>
  collections.map((path) => ({ collection: parentOf(path) || null, role: "admin" }));

const homesOf = (world: World, names: string[]) =>
  [...world.models, ...world.trash.flatMap(({ contents }) => contents ?? [])]
    .filter(({ name }) => names.includes(name))
    .map(({ collection }) => collection);

function isStored(world: World, sha256: string): boolean {
  const all = [...world.models, ...world.trash.flatMap(({ contents }) => contents ?? [])];
  return all.some(({ files }) => files.some((file) => file.sha256 === sha256));
}

const NOBODY: Need[] = [{ collection: null, role: "admin" }];

/**
 * What a step in the Library asks of somebody who is not an administrator.
 *
 * What they may not see can make some steps end in another way than their own page suggests, such
 * as an upload of bytes that a hidden Model holds. Those are left to the administrator.
 */
export function needsOf(step: LibraryStep, world: World): Need[] {
  switch (step.act) {
    case "favorite":
      return homesOf(world, [step.model]).map((collection) => ({ collection, role: "view" }));
    case "create-collection":
      return parents([step.collection]);
    case "rename-collection":
    case "delete-collection":
      return administer(world, [step.collection]);
    case "describe-collection":
    case "tag-collection":
    case "cover-collection":
    case "uncover-collection":
      return edit(step.collection);
    case "upload":
      return step.files.some(({ sha256 }) => isStored(world, sha256))
        ? NOBODY
        : edit(step.collection);
    case "move":
      return edit(step.from, step.to);
    case "undo-move":
      return edit(step.from, step.to);
    case "move-several":
      return [
        ...edit(step.from, step.to),
        ...administer(world, step.collections),
        ...(step.collections.length ? [{ collection: step.to, role: "admin" as const }] : []),
      ];
    case "delete-several":
      return [...edit(step.from), ...administer(world, step.collections)];
    case "tag-several":
    case "undo-tag":
    case "undo-delete":
      return edit(step.from);
    default:
      if ("models" in step) return edit(...homesOf(world, step.models));
      return "model" in step ? edit(...homesOf(world, [step.model])) : [];
  }
}
