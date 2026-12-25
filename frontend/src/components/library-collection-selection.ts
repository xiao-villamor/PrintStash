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
