import type { World } from "../../observer/world.ts";

/** Whether a multipart set is in a collection or in what it holds, also one that is in Trash. */
export const holdsSets = ({ sets = [], trashedSets = [] }: World, collection: string): boolean =>
  [...sets, ...trashedSets].some((set) => `${set.collection}/`.startsWith(`${collection}/`));
