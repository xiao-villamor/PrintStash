/** Hours are typed by a person, so only a limit the server accepts may leave the field. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { hoursOfLimit, limitFromHours } from "../ready-filter";

describe("limitFromHours", () => {
  it.each([
    [1.5, 5400],
    [0.02, 72],
    [48, 172800],
  ])("turns %s h into seconds", (hours, seconds) => {
    expect(limitFromHours(hours)).toBe(seconds);
  });

  it.each([null, 0, 0.01, -3, 1e9])("refuses %s", (hours) => {
    expect(limitFromHours(hours)).toBeNull();
  });
});

describe("hoursOfLimit", () => {
  it("shows a limit in hours with two decimals at most", () => {
    expect([hoursOfLimit(5400), hoursOfLimit(4000)]).toEqual([1.5, 1.11]);
  });
});
