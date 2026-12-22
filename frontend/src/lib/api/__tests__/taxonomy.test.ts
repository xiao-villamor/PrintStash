/**
 * The taxonomy API client: collections and tags.
 *
 * Collections are a tree stored as paths, and every mutation here is a specific verb on a
 * specific resource rather than a general "save the tree": moving is a PATCH of
 * `parent_id`, renaming is a PATCH of `name`, and the two are separate calls because the
 * backend re-computes every descendant's path on a rename and must not do that work for a
 * move that only changes a parent.
 *
 * Deleting takes an explicit `recursive` flag in the query, never as a default. A
 * collection with children is a whole shelf of somebody's library, and "delete this and
 * everything under it" has to be something the caller asked for in as many words.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { aCollectionPermission } from "@/test-support/permissions";
import {
  createCollection,
  createTag,
  deleteCollection,
  deleteCollectionPermission,
  deleteTag,
  getCollectionReadme,
  listCollectionChildren,
  listCollectionPermissions,
  lookupCollection,
  lookupCollectionById,
  listTags,
  moveCollection,
  renameCollection,
  replaceCollectionTags,
  searchCollections,
  setCollectionReadme,
  updateCollectionPermission,
  uploadCollectionImage,
} from "@/lib/api/taxonomy";

import { anEditingBase } from "@/test-support/factories";
import { expectRequest, fetchMock, lastBody, lastCall, respondWith } from "./_wire";

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const BASE = anEditingBase({ edit_version: 4 });
const SAVED = anEditingBase({ edit_version: 5 });

describe("collections", () => {
  it("looks up a saved collection by id", async () => {
    respondWith({ collection: { id: 1, name: "Functional" }, ancestors: [] });

    await lookupCollectionById(1);

    expectRequest("/api/v1/collections/lookup?id=1");
  });

  it("creates one", async () => {
    respondWith({ id: 1, name: "Functional" });

    await createCollection({ name: "Functional", parent_id: null });

    expectRequest("/api/v1/collections", "POST");
    expect(lastBody()).toMatchObject({ name: "Functional" });
  });

  it("deletes one on its own by default", async () => {
    respondWith(null, 204);

    await deleteCollection(1);

    // No `recursive` unless asked: a shelf of somebody's library is not
    // something to remove by default.
    expectRequest("/api/v1/collections/1", "DELETE");
  });

  it("deletes one with its children only when asked", async () => {
    respondWith(null, 204);

    await deleteCollection(1, true);

    expectRequest("/api/v1/collections/1?recursive=true", "DELETE");
  });

  it("moves one by changing only its parent", async () => {
    respondWith({ id: 1, name: "Functional" });

    await moveCollection(1, 4);

    expectRequest("/api/v1/collections/1", "PATCH");
    expect(lastBody()).toEqual({ parent_id: 4 });
  });

  it("moves one to the root with an explicit null parent", async () => {
    respondWith({ id: 1, name: "Functional" });

    await moveCollection(1, null);

    expect(lastBody()).toEqual({ parent_id: null });
  });

  it("renames one by changing only its name", async () => {
    respondWith({ id: 1, name: "Renamed", ...SAVED });

    await renameCollection(1, "Renamed", BASE);

    // A separate call from the move: a rename re-computes every descendant's
    // path and a move must not pay for that.
    expect(lastBody()).toEqual({ name: "Renamed" });
  });

  it("replaces direct collection tags", async () => {
    respondWith({ id: 1, tags: ["Workshop"], ...SAVED });

    await replaceCollectionTags(1, ["Workshop"], BASE);

    expectRequest("/api/v1/collections/1/tags", "PUT");
    expect(lastBody()).toEqual({ tags: ["Workshop"] });
  });
});

describe("saving a collection someone else may have changed", () => {
  const saves = [
    { part: "name", save: () => renameCollection(1, "Renamed", BASE) },
    { part: "tags", save: () => replaceCollectionTags(1, ["Workshop"], BASE) },
    { part: "description", save: () => setCollectionReadme(1, "# Edited", BASE) },
  ];

  it.each(saves)("sends the version the $part was edited from", async ({ save }) => {
    respondWith({ ...SAVED });

    await save();

    const headers = new Headers(lastCall().init.headers);
    expect(headers.get("If-Match")).toBe(`"collection-1-e${BASE.edit_epoch}-v4"`);
    expect(headers.get("X-PrintStash-Edit-Contract")).toBe("conditional-v1");
  });

  it.each(saves)("does not confirm the $part from an older version", async ({ save }) => {
    respondWith({ ...BASE });

    await expect(save()).rejects.toThrow("Invalid editing acknowledgement");
  });
});

describe("the collection tree, a page at a time", () => {
  // A large library's whole tree took a minute to load (#295); these read one
  // level, one path or one page of matches, and never the tree.
  const page = { items: [], next_cursor: null };

  it("asks for the top level without a parent", async () => {
    respondWith(page);

    await listCollectionChildren(null);

    expectRequest("/api/v1/collections/children?limit=200");
  });

  it("asks for a folder's children from where the last page stopped", async () => {
    respondWith(page);

    await listCollectionChildren(3, "next-page");

    expectRequest("/api/v1/collections/children?limit=200&parent_id=3&cursor=next-page");
  });

  it("looks a collection up by its path", async () => {
    respondWith({ collection: {}, ancestors: [] });

    await lookupCollection("parts/brackets");

    expectRequest("/api/v1/collections/lookup?path=parts%2Fbrackets");
  });

  it("searches at the role the caller needs", async () => {
    respondWith(page);

    await searchCollections("brack", "edit");

    expectRequest("/api/v1/collections/search?q=brack&min_role=edit&limit=20");
  });

  it("reads the tree fresh rather than from the request cache", async () => {
    respondWith(page);
    await listCollectionChildren(null);
    respondWith(page);

    await listCollectionChildren(null);

    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

describe("collection readme", () => {
  it("reads it fresh", async () => {
    respondWith({ readme: "# Shelf" });

    await getCollectionReadme(1);

    // A readme someone is editing must not come from cache.
    expectRequest("/api/v1/collections/1/readme");
    expect(lastCall().init).toMatchObject({ cache: "no-store" });
  });

  it("PUTs an edit", async () => {
    respondWith({ readme: "# Edited", ...SAVED });

    await setCollectionReadme(1, "# Edited", BASE);

    expectRequest("/api/v1/collections/1/readme", "PUT");
    expect(lastBody()).toEqual({ readme: "# Edited" });
  });

  it("clears it with an explicit null", async () => {
    respondWith({ readme: null, ...SAVED });

    await setCollectionReadme(1, null, BASE);

    expect(lastBody()).toEqual({ readme: null });
  });

  it("uploads an inline image as multipart", async () => {
    respondWith({ url: "/api/v1/collections/1/images/a.webp" });

    await uploadCollectionImage(1, new File(["png"], "a.png"));

    expectRequest("/api/v1/collections/1/images", "POST");
    expect(lastCall().init.body).toBeInstanceOf(FormData);
  });
});

describe("collection permissions", () => {
  it("lists them fresh", async () => {
    respondWith([]);

    await listCollectionPermissions(1);

    // Who can see a shelf is the answer most likely to have just changed.
    expectRequest("/api/v1/collections/1/permissions");
    expect(lastCall().init).toMatchObject({ cache: "no-store" });
  });

  it("PUTs a role for one user", async () => {
    const permission = aCollectionPermission({ collection_id: 1, user_id: 7 });
    respondWith({ ...permission });

    expect(await updateCollectionPermission(1, 7, { role: "edit" })).toEqual(permission);

    expectRequest("/api/v1/collections/1/permissions/7", "PUT");
    expect(lastBody()).toEqual({ role: "edit" });
  });

  it("DELETEs a role", async () => {
    respondWith(null, 204);

    await deleteCollectionPermission(1, 7);

    expectRequest("/api/v1/collections/1/permissions/7", "DELETE");
  });
});

describe("tags", () => {
  it("lists them", async () => {
    respondWith([{ id: 1, name: "functional", slug: "functional" }]);

    await listTags();

    expectRequest("/api/v1/tags");
  });

  it("creates one", async () => {
    respondWith({ id: 1, name: "functional", slug: "functional" });

    await createTag({ name: "functional" });

    expectRequest("/api/v1/tags", "POST");
  });

  it("deletes one", async () => {
    respondWith(null, 204);

    await deleteTag(1);

    expectRequest("/api/v1/tags/1", "DELETE");
  });
});

describe("permission caller cancellation", () => {
  it("cancels an active permission read", async () => {
    let signal: AbortSignal | null | undefined;
    fetchMock.mockImplementation(
      (_url, init) =>
        new Promise<Response>((_resolve, reject) => {
          signal = init?.signal;
          signal?.addEventListener("abort", () => reject(signal?.reason), { once: true });
        }),
    );
    const controller = new AbortController();
    const pending = listCollectionPermissions(3, { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(signal?.aborted).toBe(true);
  });
});
