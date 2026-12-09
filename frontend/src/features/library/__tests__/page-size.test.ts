/** A Library page reads whole rows, as many as browse allows, and never less than a screen. */
import { describe, expect, it } from "vitest";
import { libraryPageSize } from "../page-size";

describe("libraryPageSize", () => {
  it.each([
    { columns: 7, viewportRows: 3, size: 98 },
    { columns: 8, viewportRows: 4, size: 96 },
    { columns: 5, viewportRows: 3, size: 100 },
    { columns: 1, viewportRows: 2, size: 100 },
  ])("reads $size cards for $columns columns", ({ columns, viewportRows, size }) => {
    expect(libraryPageSize(columns, viewportRows)).toBe(size);
    expect(size % columns).toBe(0);
  });
  it("still fills a screen taller than browse's whole-row page", () => {
    expect(libraryPageSize(30, 5)).toBe(100);
    expect(libraryPageSize(60, 2)).toBe(100);
  });
  it("treats an unmeasured grid as one column", () => {
    expect(libraryPageSize(0, 1)).toBe(100);
  });
});
