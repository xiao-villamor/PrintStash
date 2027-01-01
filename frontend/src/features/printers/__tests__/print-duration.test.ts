/** A run's duration is what was measured, or its elapsed time when both ends were watched. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { printDuration } from "../print-duration";

const twoDays = {
  actual_duration_s: null,
  started_at: "2026-12-28T12:00:00Z",
  finished_at: "2026-12-30T12:00:00Z",
};
const lateStart = { ...twoDays, started_at: "2026-12-30T11:59:00Z" };

describe("printDuration", () => {
  it.each([
    { run: "an end noticed after two days offline", window: twoDays },
    { run: "a start noticed a minute before the end", window: lateStart },
  ])("does not turn $run into printing time", ({ window }) => {
    expect(printDuration({ ...window, elapsed_known: false })).toBeNull();
  });

  it.each([0, 5400])("keeps a measured %i seconds when the elapsed time is unknown", (measured) => {
    const run = { ...twoDays, elapsed_known: false, actual_duration_s: measured };

    expect(printDuration(run)).toBe(measured);
  });

  it("prefers a measured zero to a known elapsed time", () => {
    expect(printDuration({ ...twoDays, elapsed_known: true, actual_duration_s: 0 })).toBe(0);
  });

  it("uses the elapsed time of a watched run", () => {
    expect(printDuration({ ...twoDays, elapsed_known: true })).toBe(172_800);
  });

  it("uses the elapsed time when an older server does not say whether it is known", () => {
    expect(printDuration(twoDays)).toBe(172_800);
  });
});
