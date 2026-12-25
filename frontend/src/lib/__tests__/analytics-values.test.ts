/** Daily evidence preserves empty buckets when rendering measured values. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { dailyAnalyticsValues } from "../analytics-values";

describe("calendar sparkline values", () => {
  it("keeps missing calendar days as null between observed values", () => {
    expect(
      dailyAnalyticsValues("2026-03-07T08:00:00Z", "2026-03-10T00:00:00Z", [
        ["2026-03-07", 0],
        ["2026-03-09", 1.2],
      ]),
    ).toEqual([0, null, 1.2]);
  });
});
