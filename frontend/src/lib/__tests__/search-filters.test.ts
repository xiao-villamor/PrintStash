/** Canonical URLs preserve normalized saved filters without model output or parse intent. */
// @vitest-environment node
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { holds } from "@/test-support/properties";
import type { SavedViewFilters } from "@/types";
import {
  hasSearchFilters,
  historyFilters,
  nonnegativeInteger,
  readSearchFilters,
  writeSearchFilters,
} from "@/lib/search-filters";

const text = fc.string({ minLength: 1, maxLength: 6, unit: "grapheme" });
const optional = <T>(value: fc.Arbitrary<T>) => fc.option(value, { nil: undefined });
const some = <T>(...choices: T[]) => fc.subarray(choices);
const anyFilters: fc.Arbitrary<SavedViewFilters> = fc.record({
  library_view: fc.constantFrom("all", "grouped", "multipart"),
  collection: optional(text),
  direct: fc.boolean(),
  tag: fc.array(text),
  favorites: fc.boolean(),
  printer_id: optional(fc.integer({ min: 1, max: 2147483647 })),
  printer_presence: optional(fc.constantFrom("any", "none")),
  printed: optional(fc.boolean()),
  print_outcome: some("queued", "printing", "completed", "cancelled", "failed"),
  material_type: fc.array(text),
  file_type: some("stl", "3mf", "gcode", "step", "resin"),
  revision_status: some("known_good", "needs_test", "failed", "archived"),
  storage: some("vault", "external"),
  slicer_name: fc.array(text),
  printer_model: fc.array(text),
  uploaded_after: optional(text),
  uploaded_before: optional(text),
  printed_after: optional(text),
  printed_before: optional(text),
  print_duration_min_s: optional(fc.nat({ max: 2147483647 })),
  print_duration_max_s: optional(fc.nat({ max: 2147483647 })),
  has_similar_candidates: optional(fc.boolean()),
});

describe("Search filter URLs", () => {
  it("reads a file type however its case was written", () => {
    expect(readSearchFilters(new URLSearchParams("file_type=3MF")).file_type).toEqual(["3mf"]);
  });

  it("keeps the identity of the chosen collection", () => {
    const params = new URLSearchParams("c=alfa&cid=13");

    expect(readSearchFilters(params)).toMatchObject({ collection: "alfa", collection_id: 13 });
    expect(writeSearchFilters(readSearchFilters(params)).toString()).toBe("c=alfa&cid=13");
  });

  it("carries every filter through the URL", async () => {
    await holds(
      fc.property(anyFilters, (filters) => {
        expect(readSearchFilters(writeSearchFilters(filters))).toEqual(filters);
      }),
    );
  });

  it("leaves the default order out of the URL", () => {
    const saved = { library_view: "all", direct: false, tag: [], favorites: false } as const;
    const write = (filters: Partial<SavedViewFilters>) =>
      writeSearchFilters({ ...saved, tag: [], ...filters }).toString();

    expect(write({ q: "bracket", sort: "name-asc" })).toBe("q=bracket&sort=name-asc");
    expect(write({ q: "", sort: "relevance" })).toBe("");
    expect(write({})).toBe("");
  });

  it.each([
    { typed: null, read: undefined },
    { typed: "12x", read: undefined },
    { typed: "1.5", read: undefined },
    { typed: "2147483647", read: 2147483647 },
    { typed: "2147483648", read: undefined },
  ])("reads the whole number $typed as $read", ({ typed, read }) => {
    expect(nonnegativeInteger(typed)).toBe(read);
  });

  it("knows whether a saved view narrows anything", () => {
    const view = { library_view: "all", direct: false, tag: [], favorites: false } as const;

    expect(hasSearchFilters({ ...view, tag: [] })).toBe(false);
    expect(hasSearchFilters({ ...view, tag: ["Desk"] })).toBe(true);
  });

  it("preserves the resin format in a saved search", () => {
    const params = writeSearchFilters(
      { library_view: "all", direct: true, tag: [], favorites: false, file_type: ["resin"] },
      "",
      "date-desc",
    );
    expect(readSearchFilters(params).file_type).toEqual(["resin"]);
  });

  it.each(["grouped", "multipart"] as const)("preserves the saved %s view", (library_view) => {
    const params = writeSearchFilters({ library_view, direct: true, tag: [], favorites: false });
    expect(readSearchFilters(params).library_view).toBe(library_view);
  });

  it("roundtrips actual history including a zero lower bound", () => {
    const filters = {
      library_view: "all" as const,
      direct: false,
      favorites: false,
      tag: ["fixtures"],
      printed: true,
      printed_after: "2026-08-01T00:00:00Z",
      printed_before: "2026-09-01T00:00:00Z",
      print_duration_min_s: 0,
      print_duration_max_s: 10800,
    };
    const params = writeSearchFilters(filters, "bracket", "printed-desc");
    expect(readSearchFilters(params)).toMatchObject(filters);
    expect(params.get("q")).toBe("bracket");
    expect(params.get("sort")).toBe("printed-desc");
    expect(params.has("parse")).toBe(false);
  });
  it("drops invalid numeric browser input", () => {
    expect(
      historyFilters(new URLSearchParams("print_duration_min_s=-1&print_duration_max_s=invalid")),
    ).toEqual({
      printed_after: undefined,
      printed_before: undefined,
      print_duration_min_s: undefined,
      print_duration_max_s: undefined,
    });
  });
});
