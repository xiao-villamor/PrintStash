/** Failure categories have one translated name each. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { failureCategoryLabel, isFailureCategory } from "@/lib/failure-categories";

describe("failureCategoryLabel", () => {
  it("names a known category", () => {
    expect(failureCategoryLabel("clog")).toBe("Nozzle clog");
  });

  it("has no name for a category this version does not know", () => {
    expect(isFailureCategory("warping")).toBe(false);
    expect(failureCategoryLabel("warping")).toBeNull();
  });
});
