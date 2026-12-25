import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { collectionCoverage, modelSelection } from "@/components/library-collection-selection";
import type { CollectionNodeRead, ModelListItem } from "@/types";
import type { SelectedModel } from "@/types/library-browse";
import type { LibraryListing } from "./use-library-snapshot";

type CollectionRows = ReadonlyMap<number, CollectionNodeRead>;

/**
 * The Models picked one by one or by range, next to those a selected folder
 * already implies.
 *
 * `toggleModel` keeps its identity across toggles, and each gesture reads the
 * order and selection of the same commit even during a pending render.
 * `clearItems` leaves an already empty selection alone: it must not render the
 * departing grid urgently before Router commits the destination and starts its
 * critical reads.
 *
 * `pickedModels` returns the Models as they were when picked, because a write
 * needs their edit versions.
 */
export function useModelSelection(
  { models, modelPositions }: Pick<LibraryListing, "models" | "modelPositions">,
  collectionRows: CollectionRows,
  setCollectionRows: (rows: CollectionRows) => void,
) {
  const [modelIds, setModelIds] = useState<ReadonlySet<number>>(new Set());
  const lastModel = useRef<number | null>(null);
  const modelRows = useRef<Map<number, SelectedModel>>(new Map());
  const inputs = useRef({ models, modelPositions, modelIds, collectionRows });
  useLayoutEffect(() => {
    inputs.current = { models, modelPositions, modelIds, collectionRows };
  }, [models, modelPositions, modelIds, collectionRows]);
  const toggleModel = useCallback(
    (id: number, range = false) => {
      const { models, modelPositions, modelIds, collectionRows } = inputs.current;
      const to = modelPositions.get(id);
      const clicked = to === undefined ? undefined : models[to];
      const selection = clicked
        ? modelSelection(clicked, modelIds, collectionRows.values())
        : ({ kind: "none" } as const);
      if (selection.kind === "implied") {
        lastModel.current = id;
        const remaining = new Map(collectionRows);
        for (const collection of selection.collections) remaining.delete(collection.id);
        setCollectionRows(remaining);
        const explicit = new Set(modelIds);
        explicit.delete(id);
        for (const model of models) {
          if (
            model.id !== id &&
            modelSelection(model, modelIds, selection.collections).kind === "implied" &&
            modelSelection(model, modelIds, remaining.values()).kind !== "implied"
          ) {
            explicit.add(model.id);
            modelRows.current.set(model.id, model);
          }
        }
        setModelIds(explicit);
        return;
      }
      const anchor = lastModel.current;
      const selectingRange = range && anchor !== null;
      const from = selectingRange ? modelPositions.get(anchor) : undefined;
      const rangeModels =
        from !== undefined && to !== undefined
          ? models.slice(Math.min(from, to), Math.max(from, to) + 1)
          : [];
      lastModel.current = id;
      const explicitRange =
        collectionRows.size === 0
          ? rangeModels
          : rangeModels.filter(
              (model) =>
                modelSelection(model, modelIds, collectionRows.values()).kind !== "implied",
            );
      for (const model of explicitRange) modelRows.current.set(model.id, model);
      if (clicked) modelRows.current.set(id, clicked);
      setModelIds((previous) => {
        const next = new Set(previous);
        if (selectingRange && rangeModels.length > 0)
          explicitRange.forEach((model) => next.add(model.id));
        else if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
    },
    [setCollectionRows],
  );

  const clear = useCallback(() => {
    setModelIds(new Set());
    lastModel.current = null;
  }, []);
  const clearItems = useCallback(() => {
    setModelIds((current) => (current.size === 0 ? current : new Set()));
  }, []);
  function dropImplied(collection: CollectionNodeRead) {
    const explicit = new Set(modelIds);
    for (const modelId of modelIds) {
      const model = modelRows.current.get(modelId);
      if (model && modelSelection(model, modelIds, [collection]).kind === "implied") {
        explicit.delete(modelId);
      }
    }
    if (explicit.size !== modelIds.size) setModelIds(explicit);
  }
  function select(rows: SelectedModel[], collections: Iterable<CollectionNodeRead>) {
    const isImplied = collectionCoverage(collections);
    const explicit = new Set<number>();
    const snapshots = new Map<number, SelectedModel>();
    for (const model of rows) {
      snapshots.set(model.id, model);
      if (!isImplied(model)) explicit.add(model.id);
    }
    setModelIds(explicit);
    modelRows.current = snapshots;
  }
  return {
    modelIds,
    toggleModel,
    clear,
    clearItems,
    dropImplied,
    select,
    includesModel: (model: ModelListItem) =>
      collectionRows.size === 0
        ? modelIds.has(model.id)
        : modelSelection(model, modelIds, collectionRows.values()).kind !== "none",
    pickedModels: () =>
      [...modelIds].map((id) => {
        const model = modelRows.current.get(id);
        if (!model) throw new Error("selected_model_snapshot_missing");
        return model;
      }),
  };
}
