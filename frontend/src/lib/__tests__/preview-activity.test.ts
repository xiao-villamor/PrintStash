/** Preview progress reports server counts, including incomplete and failed work. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { aPreviewActivity } from "@/test-support/factories";
import { lowerBaseline, previewProgress, previewRunActivity } from "../preview-activity";

describe("previewProgress", () => {
  it("reports completed work without estimating from queue size", () => {
    expect(
      previewProgress(aPreviewActivity({ total: 100, completed: 25, remaining: 75 })),
    ).toMatchObject({
      total: 100,
      processed: 25,
      succeeded: 25,
      progress: 25,
      detail: { values: { total: 100, completed: 25, remaining: 75, skipped: 0, failed: 0 } },
    });
  });
  it("reports non-generated tasks separately", () => {
    expect(
      previewProgress(
        aPreviewActivity({ total: 100, completed: 25, remaining: 50, skipped: 20, failed: 5 }),
      ),
    ).toMatchObject({
      processed: 50,
      succeeded: 25,
      skipped: 20,
      failed: 5,
      progress: 50,
    });
  });
  it("handles an empty library", () => {
    expect(previewProgress(aPreviewActivity()).progress).toBe(100);
  });
});

describe("previewRunActivity", () => {
  it("leaves out previews that were settled before the run", () => {
    expect(
      previewRunActivity(
        aPreviewActivity({ total: 101, completed: 98, skipped: 2, failed: 1, remaining: 0 }),
        { completed: 97, skipped: 2, failed: 0 },
      ),
    ).toMatchObject({ total: 2, completed: 1, skipped: 0, failed: 1, remaining: 0 });
  });
  it("rejects a baseline that was not lowered against the counts", () => {
    expect(() =>
      previewRunActivity(aPreviewActivity({ total: 3, remaining: 3 }), {
        completed: 3,
        skipped: 0,
        failed: 0,
      }),
    ).toThrow("Preview run baseline exceeds the observed counts");
  });
});

describe("lowerBaseline", () => {
  it("returns requeued previews to the run", () => {
    expect(
      lowerBaseline(
        { completed: 3, skipped: 1, failed: 2 },
        aPreviewActivity({ total: 6, completed: 1, skipped: 1, failed: 1, remaining: 3 }),
      ),
    ).toEqual({ completed: 1, skipped: 1, failed: 1 });
  });
});
