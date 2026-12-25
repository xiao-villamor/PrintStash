import type { CollectionNodeRead } from "@/types";
import type { SelectedModel } from "@/types/library-browse";

export type ModelSelection =
  | { kind: "none" }
  | { kind: "explicit" }
  | { kind: "implied"; collections: CollectionNodeRead[] };

export function modelSelection(
  model: Pick<SelectedModel, "id" | "collection" | "collection_id">,
  explicit: ReadonlySet<number>,
  collections: Iterable<CollectionNodeRead>,
): ModelSelection {
  const covering = Array.from(collections).filter(
    ({ id, path }) => model.collection_id === id || model.collection?.startsWith(`${path}/`),
  );
  if (covering.length > 0) return { kind: "implied", collections: covering };
  return explicit.has(model.id) ? { kind: "explicit" } : { kind: "none" };
}

export function collectionCoverage(collections: Iterable<CollectionNodeRead>) {
  const ids = new Set<number>();
  const paths = new Set<string>();
  for (const { id, path } of collections) {
    ids.add(id);
    paths.add(path);
  }

  return (model: Pick<SelectedModel, "collection_id" | "collection">) => {
    if (model.collection_id !== null && ids.has(model.collection_id)) return true;
    const path = model.collection;
    if (path === null || paths.size === 0) return false;
    for (let slash = path.indexOf("/"); slash !== -1; slash = path.indexOf("/", slash + 1)) {
      if (paths.has(path.slice(0, slash))) return true;
    }
    return false;
  };
}
