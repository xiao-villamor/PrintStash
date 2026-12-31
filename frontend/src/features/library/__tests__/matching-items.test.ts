/**
 * A selection is read in several answers, and a lost connection may fall between
 * any two of them. Reading on must neither repeat nor skip an item, and an answer
 * that cannot be understood must leave nothing behind.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { aLibrarySelectionPage, aModelListItem } from "@/test-support/factories";
import { json } from "@/test-support/render";
import type { LibrarySelectionPage } from "@/types/library-browse";
import { MATCHING_ITEMS_LIMIT, MatchingItems, TooManyMatchingItems } from "../matching-items";

const VIEW = { view: "all", sort: "date-desc", limit: 24 } as const;
const NEVER = new AbortController().signal;
const first = aModelListItem({ id: 1, collection: "parts", tags: ["draft", "spare"] });
const second = aModelListItem({ id: 2, edit_version: 6 });

function answers(...queue: (Partial<LibrarySelectionPage> | Error)[]) {
  const fetched: URLSearchParams[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn<typeof fetch>(async (input) => {
      fetched.push(new URL(String(input), "http://test").searchParams);
      const next = queue.shift();
      if (next === undefined) throw new Error("no answer left");
      if (next instanceof Error) throw next;
      return json(next);
    }),
  );
  return fetched;
}

afterEach(() => vi.unstubAllGlobals());

describe("MatchingItems", () => {
  it("names the labels each Model refers to", async () => {
    answers(aLibrarySelectionPage([first, second], { multipart: [{ id: 9, name: "Kit" }] }));
    const items = new MatchingItems(VIEW);

    await items.readOn(NEVER, () => {});

    expect(items.models).toEqual(
      [first, second].map(({ id, name, edit_epoch, edit_version, collection, tags }) =>
        expect.objectContaining({ id, name, edit_epoch, edit_version, collection, tags }),
      ),
    );
    expect(items.multipart).toEqual([{ id: 9, name: "Kit" }]);
    expect([items.count, items.total]).toEqual([3, 3]);
  });

  it("leaves the page size to the server", async () => {
    const fetched = answers(aLibrarySelectionPage([first]));

    await new MatchingItems(VIEW).readOn(NEVER, () => {});

    expect(fetched.map((search) => search.has("limit"))).toEqual([false]);
  });

  it("reads on after a failure without repeating an item", async () => {
    const fetched = answers(
      aLibrarySelectionPage([first], { total: 2, next_cursor: "next" }),
      new TypeError("Failed to fetch"),
      aLibrarySelectionPage([second], { total: 2 }),
    );
    const items = new MatchingItems(VIEW);
    await expect(items.readOn(NEVER, () => {})).rejects.toThrow("Failed to fetch");
    expect(items.count).toBe(1);

    await items.readOn(NEVER, () => {});

    expect(items.models.map((model) => model.id)).toEqual([1, 2]);
    expect(fetched.map((search) => search.get("cursor"))).toEqual([null, "next", "next"]);
  });

  it("keeps nothing of an answer that names an unknown label", async () => {
    answers(aLibrarySelectionPage([second, first], { collections: [] }));
    const items = new MatchingItems(VIEW);

    await expect(items.readOn(NEVER, () => {})).rejects.toThrow("matching_item_label_missing");

    expect(items.count).toBe(0);
  });

  it("keeps nothing of an answer that arrives after a cancel", async () => {
    answers(aLibrarySelectionPage([first]));
    const controller = new AbortController();
    const items = new MatchingItems(VIEW);
    const reading = items.readOn(controller.signal, () => {});

    controller.abort();

    await expect(reading).rejects.toMatchObject({ name: "AbortError" });
    expect(items.count).toBe(0);
  });

  it("reads a view as large as the ceiling", async () => {
    answers(aLibrarySelectionPage([first], { total: MATCHING_ITEMS_LIMIT }));
    const items = new MatchingItems(VIEW);

    await items.readOn(NEVER, () => {});

    expect(items.count).toBe(1);
  });

  it("refuses a view past the ceiling at its first answer", async () => {
    answers(
      aLibrarySelectionPage([first], { total: MATCHING_ITEMS_LIMIT + 1, next_cursor: "next" }),
    );
    const items = new MatchingItems(VIEW);

    await expect(items.readOn(NEVER, () => {})).rejects.toBeInstanceOf(TooManyMatchingItems);

    expect(items.count).toBe(0);
  });
});
