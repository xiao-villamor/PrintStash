/** Two reads feed one screen: every Model appears once, under what it still needs. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { aModelListItem, aPrintableModel } from "@/test-support/factories";
import { printableSections } from "../printable";

function found(id: number, override?: Parameters<typeof aPrintableModel>[0]) {
  return aPrintableModel({ model: aModelListItem({ id }), ...override });
}
const ids = (items: ReturnType<typeof found>[]) => items.map((item) => item.model.id);

describe("printableSections", () => {
  it("files an item by its reasons rather than by the read that found it", () => {
    const sections = printableSections(
      [found(1), found(2, { reasons: ["weight_unknown"] })],
      [found(3, { reasons: ["feed_unknown"] })],
    );
    expect([ids(sections.ready), ids(sections.check)]).toEqual([[1], [2, 3]]);
  });

  it("lists a Model once when it became ready between the reads", () => {
    const sections = printableSections(
      [found(1, { reasons: ["spool_uncertain"] })],
      [found(1), found(1, { reasons: ["time_unknown"] })],
    );
    expect([ids(sections.ready), ids(sections.check)]).toEqual([[1], []]);
  });
});
