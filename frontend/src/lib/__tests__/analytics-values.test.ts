/** Daily evidence keeps a place for every day, so a gap reads as a day without prints. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { dailyCounts } from "../analytics-values";

describe("dailyCounts", () => {
  it("splits each day into the flagged prints and the rest, with empty days between them", () => {
    expect(
      dailyCounts(
        "2026-03-07T08:00:00Z",
        "2026-03-10T00:00:00Z",
        [
          { bucket: "2026-03-07", flagged: 0, total: 2 },
          { bucket: "2026-03-09", flagged: 1, total: 4 },
        ],
        3,
      ),
    ).toEqual([
      { bucket: "2026-03-07", flagged: 0, rest: 2 },
      { bucket: "2026-03-08", flagged: 0, rest: 0 },
      { bucket: "2026-03-09", flagged: 1, rest: 3 },
    ]);
  });

  it("starts thirty days back when the longer window begins without prints", () => {
    const days = dailyCounts("2026-01-01T00:00:00Z", "2026-03-31T00:00:00Z", [
      { bucket: "2026-03-20", flagged: 1, total: 1 },
    ]);
    expect(days[0]?.bucket).toBe("2026-03-01");
    expect(days).toHaveLength(30);
  });

  it("goes further back to the first day that has prints", () => {
    const days = dailyCounts("2026-01-01T00:00:00Z", "2026-03-31T00:00:00Z", [
      { bucket: "2026-02-10", flagged: 1, total: 1 },
    ]);
    expect(days[0]).toEqual({ bucket: "2026-02-10", flagged: 1, rest: 0 });
  });
});
