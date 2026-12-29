/*
 * The filtered outliner shows only the folders on the way to what matched, named
 * from the labels the server sends with each item. If a label were paired with
 * the wrong path segment, a folder would appear under another folder's name; if
 * a shared ancestor were built twice, one folder would show up as two.
 */
// @vitest-environment node

import { setLocale } from "@/lib/locale";
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { holds } from "@/test-support/properties";

import { aCollectionNode } from "@/test-support/factories";
import {
  ancestorPaths,
  buildFilteredTree,
  labelledChain,
  type FilteredFolder,
} from "@/lib/collection-tree";

/** An entry whose label names only the last folders of its path, as a reader sees it. */
const folderEntry = fc
  .array(fc.constantFrom("a", "b", "c"), { minLength: 1, maxLength: 4 })
  .chain((folders) =>
    fc.integer({ min: 1, max: folders.length }).map((visible) => ({
      path: folders.join("/"),
      label: folders.slice(-visible).join("/"),
    })),
  );

function pathsOf(folders: FilteredFolder[]): string[] {
  return folders.flatMap((folder) => [folder.path, ...pathsOf(folder.children)]);
}

describe("ancestorPaths", () => {
  it("lists the paths above a folder from the root down", () => {
    expect(ancestorPaths("parts/brackets/small")).toEqual(["parts", "parts/brackets"]);
  });

  it("returns nothing for a top-level folder", () => {
    expect(ancestorPaths("parts")).toEqual([]);
  });
});

describe("labelledChain", () => {
  it("pairs every name with its path", () => {
    expect(labelledChain("parts/wall-brackets", "Parts/Wall Brackets")).toEqual([
      { path: "parts", name: "Parts" },
      { path: "parts/wall-brackets", name: "Wall Brackets" },
    ]);
  });

  it("names the last folders when ancestors above them are hidden", () => {
    expect(labelledChain("parts/brackets/small", "Brackets/Small")).toEqual([
      { path: "parts/brackets", name: "Brackets" },
      { path: "parts/brackets/small", name: "Small" },
    ]);
  });
});

describe("buildFilteredTree", () => {
  it("keeps a matched collection when a leaf in it follows", () => {
    const node = aCollectionNode({ path: "parts" });

    const [folder] = buildFilteredTree([
      { path: "parts", label: "Parts", node },
      { path: "parts", label: "Parts" },
    ]);

    expect(folder.node).toBe(node);
  });

  it("shows every matched folder exactly once", async () => {
    await holds(
      fc.property(fc.array(folderEntry), (entries) => {
        const paths = pathsOf(buildFilteredTree(entries));

        expect(new Set(paths).size).toBe(paths.length);
        expect(paths).toEqual(expect.arrayContaining(entries.map((entry) => entry.path)));
      }),
    );
  });

  it("sorts sibling folders using Chinese collation", () => {
    setLocale("zh-CN");
    try {
      const tree = buildFilteredTree([
        { path: "root/middle", label: "Root/中" },
        { path: "root/north", label: "Root/北" },
      ]);
      expect(tree[0].children.map((folder) => folder.path)).toEqual(["root/north", "root/middle"]);
    } finally {
      setLocale("en");
    }
  });
  it("builds a shared ancestor once", () => {
    const tree = buildFilteredTree([
      { path: "parts/brackets", label: "Parts/Brackets" },
      { path: "parts/gears", label: "Parts/Gears" },
    ]);

    expect(tree.map((folder) => folder.children.map((child) => child.name))).toEqual([
      ["Brackets", "Gears"],
    ]);
  });

  it("sorts siblings by name", () => {
    const tree = buildFilteredTree([
      { path: "toys", label: "Toys" },
      { path: "anchors", label: "Anchors" },
    ]);

    expect(tree.map((folder) => folder.name)).toEqual(["Anchors", "Toys"]);
  });

  it("keeps the collection an entry names", () => {
    const node = aCollectionNode({ id: 9, path: "parts", name: "Parts" });

    const tree = buildFilteredTree([{ path: "parts", label: "Parts", node }]);

    expect(tree[0].node?.id).toBe(9);
  });

  it("leaves a folder reached only as an ancestor without a collection", () => {
    const tree = buildFilteredTree([{ path: "parts/brackets", label: "Parts/Brackets" }]);

    expect(tree[0].node).toBeNull();
  });

  it("starts a hidden ancestor's subtree at the first visible folder", () => {
    const tree = buildFilteredTree([{ path: "parts/brackets/small", label: "Brackets/Small" }]);

    expect(tree.map((folder) => folder.path)).toEqual(["parts/brackets"]);
  });
});
