import type { LibraryItem } from "./use-library-snapshot";

export type { LibraryItem };

/** Where an item opens, which also names its card in the virtual list. */
export function libraryItemKey(item: LibraryItem): string {
  return `/${item.kind === "model" ? "models" : "multipart-models"}/${item.value.id}`;
}
