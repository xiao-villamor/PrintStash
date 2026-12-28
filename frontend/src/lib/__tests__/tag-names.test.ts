/**
 * The upload dialog and the server must agree on when two names are one tag.
 * If they differ, a file is filed under a tag that nobody chose.
 */
import { describe, expect, it } from "vitest";
import { tagFormValue, tagKey } from "@/lib/tag-names";

describe("tagKey", () => {
  it.each([
    ["Heavy Duty", "heavy-duty"],
    ["Heavy Duty", " HEAVY_DUTY "],
    ["red, blue", "red blue"],
    ["Игрушки", "игрушки"],
    ["Café", "Cafe\u0301"],
  ])("treats %s and %s as one tag", (left, right) => {
    expect(tagKey(left)).toBe(tagKey(right));
  });

  it.each([
    ["实用", "送人"],
    ["PLA", "PLA+"],
  ])("keeps %s and %s apart", (left, right) => {
    expect(tagKey(left)).not.toBe(tagKey(right));
  });
});

describe("tagFormValue", () => {
  it("sends nothing without tags", () => {
    expect(tagFormValue([])).toBeUndefined();
  });

  it("keeps a name with a comma as one tag", () => {
    expect(tagFormValue(["red, blue", "实用"])).toBe("red  blue,实用");
  });
});
