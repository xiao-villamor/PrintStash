/** A folder's archives are read page by page until the server's total is reached. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { nextArchiveOffset } from "@/features/library/source-archives";
import type { SourceArchive, SourceArchivePage } from "@/types";

const archive: SourceArchive = {
  id: 1,
  name: "kit.zip",
  format: "zip",
  size_bytes: 1,
  modified_at: null,
  collection_id: null,
  library_id: 1,
  library_name: "NAS",
};

function page(count: number, total: number): SourceArchivePage {
  return { items: Array.from({ length: count }, () => archive), total };
}

describe("nextArchiveOffset", () => {
  it("continues after the archives already loaded", () => {
    expect(nextArchiveOffset([page(100, 250), page(100, 250)])).toBe(200);
  });

  it("stops once every archive is loaded", () => {
    expect(nextArchiveOffset([page(100, 150), page(50, 150)])).toBeUndefined();
  });

  it("stops on an empty page even when the total says more", () => {
    expect(nextArchiveOffset([page(100, 150), page(0, 150)])).toBeUndefined();
  });
});
