/** Recent folders accept only documented stored shapes and keep collection identity strict. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { aOutlinerModel } from "@/test-support/factories";
import { treeModelFolderHref, useRecentFolders } from "../collection-navigation";
import { collectionIdentity } from "../url";

function Harness({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>;
}

function recent(userId: number | null = 1) {
  return renderHook(() => useRecentFolders(undefined, false, userId), { wrapper: Harness });
}

/** The stored shapes these tests write, including malformed ones. */
type Stored = string | number | null | readonly Stored[];

function store(key: string, value: Stored) {
  localStorage.setItem(key, JSON.stringify(value));
}

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("collectionIdentity", () => {
  it.each([
    ["c=parts&cid=7", 7],
    ["cid=7", null],
    ["c=parts", null],
    ["c=parts&cid=07", null],
    ["c=parts&cid=-1", null],
    ["c=parts&cid=99999999999999999999", null],
  ])("reads %s as %s", (query, expected) => {
    expect(collectionIdentity(new URLSearchParams(query))).toBe(expected);
  });
});

describe("treeModelFolderHref", () => {
  const model = aOutlinerModel({ collection: "parts", collection_id: 7 });

  it.each([
    ["grouped", false, "grouped"],
    ["grouped", true, "all"],
    ["all", false, "all"],
    ["multipart", false, "all"],
  ] as const)("opens %s with narrowed=%s as %s", (view, narrowed, expected) => {
    expect(treeModelFolderHref(model, { view, sort: "name-asc", narrowed })).toBe(
      `/?type=${expected}&sort=name-asc&scope=here&c=parts&cid=7`,
    );
  });
});

describe("useRecentFolders", () => {
  it("has no folders for a signed-out reader", () => {
    store("ps-recent-folders", ["parts"]);
    expect(recent(null).result.current.hasFolders).toBe(false);
  });

  it("keeps well-formed folders owned by the reader", () => {
    store("ps-recent-folders-identified.1", [[3, "parts", "Parts"]]);
    expect(recent().result.current.hasFolders).toBe(true);
  });

  it.each([
    ["a wrong arity", [[3, "parts"]]],
    ["a fractional identity", [[1.5, "parts", "Parts"]]],
    ["a zero identity", [[0, "parts", "Parts"]]],
    ["an empty path", [[null, "", "Parts"]]],
    ["a non-text label", [[null, "parts", 4]]],
    ["a non-tuple", ["parts"]],
  ])("drops an owned folder with %s", (_case, value) => {
    store("ps-recent-folders-identified.1.reviewed", 1);
    store("ps-recent-folders-identified.1", value);
    expect(recent().result.current.hasFolders).toBe(false);
  });

  it("reviews the shared identified list before older formats", () => {
    store("ps-recent-folders-identified", [[null, "parts", "Parts"]]);
    store("ps-recent-folders-labelled", "not a list");
    expect(recent().result.current.hasFolders).toBe(true);
  });

  it.each([
    ["a labelled pair", [["parts", "Parts"]], true],
    ["a labelled pair without a path", [["", "Parts"]], false],
    ["a labelled triple", [["parts", "Parts", "extra"]], false],
    ["a labelled pair with a numeric label", [["parts", 2]], false],
  ])("reads %s from the labelled format", (_case, value, expected) => {
    store("ps-recent-folders-labelled", value);
    expect(recent().result.current.hasFolders).toBe(expected);
  });

  it.each([
    ["a path", ["parts/bolts"], true],
    ["an empty path", [""], false],
    ["a non-text entry", [7], false],
  ])("reads %s from the oldest format", (_case, value, expected) => {
    store("ps-recent-folders", value);
    expect(recent().result.current.hasFolders).toBe(expected);
  });

  it("ignores older formats after the reader reviewed them", () => {
    localStorage.setItem("ps-recent-folders-identified.1.reviewed", "1");
    store("ps-recent-folders", ["parts"]);
    expect(recent().result.current.hasFolders).toBe(false);
  });

  it("treats unreadable storage as empty", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    expect(recent().result.current.hasFolders).toBe(false);
  });

  it("stays usable when storage refuses writes", () => {
    store("ps-recent-folders", ["parts"]);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const { result } = recent();
    act(() => result.current.clear());
    expect(result.current.hasFolders).toBe(false);
  });

  it("forgets every folder for good", () => {
    store("ps-recent-folders-identified.1", [[3, "parts", "Parts"]]);
    store("ps-recent-folders", ["legacy"]);
    const { result } = recent();
    act(() => result.current.clear());
    expect(result.current.hasFolders).toBe(false);
    expect(localStorage.getItem("ps-recent-folders-identified.1")).toBe("[]");
    expect(localStorage.getItem("ps-recent-folders-identified.1.reviewed")).toBe("1");
  });
});
