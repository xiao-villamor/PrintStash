/**
 * Batch edits use the Model snapshots picked by the user. Models covered by
 * selected folders must stay out of the explicit batch.
 */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { aCollectionNode, aModelListItem } from "@/test-support/factories";
import { useModelSelection } from "../use-model-selection";

function renderSelection() {
  const listing = { models: [], modelPositions: new Map<number, number>() };
  return renderHook(() => useModelSelection(listing, new Map(), () => {})).result;
}

describe("useModelSelection", () => {
  it("keeps only explicit matches in input order", () => {
    const selection = renderSelection();
    const folders = [
      aCollectionNode({ id: 1, path: "Parts" }),
      aCollectionNode({ id: 2, path: "Parts/Bolts" }),
      aCollectionNode({ id: 3, path: "Tools/Drills" }),
    ];
    const sibling = aModelListItem({ id: 9, collection_id: 4, collection: "Parts2/Bolts" });
    const replaced = aModelListItem({ id: 7, collection_id: 5, collection: "Parts" });
    const loose = aModelListItem({ id: 5 });
    const rows = [
      sibling,
      aModelListItem({ id: 1, collection_id: 1, collection: "Renamed" }),
      aModelListItem({ id: 2, collection_id: 2, collection: null }),
      replaced,
      aModelListItem({ id: 3, collection_id: 6, collection: "Parts/Bolts/M3" }),
      aModelListItem({ id: 4, collection_id: 7, collection: "Tools/Drills/Bits/Small" }),
      loose,
    ];

    act(() => selection.current.select(rows, folders.values()));

    expect(selection.current.pickedModels()).toEqual([sibling, replaced, loose]);
  });

  it("keeps the last snapshot for a repeated ID", () => {
    const selection = renderSelection();
    const first = aModelListItem({ id: 7 });
    const latest = aModelListItem({ id: 7, edit_version: 2, collection_id: 1 });

    act(() => selection.current.select([first, latest], [aCollectionNode({ id: 1 })]));

    expect(selection.current.pickedModels()).toEqual([latest]);
  });

  it("replaces the previous selection without folders", () => {
    const selection = renderSelection();
    const row = aModelListItem({ id: 1, collection_id: 3, collection: "Parts/Bolts" });
    act(() =>
      selection.current.select(
        [row, aModelListItem({ id: 2 })],
        [aCollectionNode({ path: "Parts" })],
      ),
    );

    act(() => selection.current.select([row], []));

    expect(selection.current.pickedModels()).toEqual([row]);
  });

  it("clears explicit picks for empty results", () => {
    const selection = renderSelection();
    act(() => selection.current.select([aModelListItem()], []));

    act(() => selection.current.select([], []));

    expect(selection.current.pickedModels()).toEqual([]);
  });

  it("treats an empty folder path as a literal prefix", () => {
    const selection = renderSelection();
    const empty = aModelListItem({ id: 1, collection: "" });
    const ordinary = aModelListItem({ id: 2, collection: "Parts/Bolts" });
    const rooted = aModelListItem({ id: 3, collection: "/Bolts" });

    act(() => selection.current.select([empty, ordinary, rooted], [aCollectionNode({ path: "" })]));

    expect(selection.current.pickedModels()).toEqual([empty, ordinary]);
  });
});
