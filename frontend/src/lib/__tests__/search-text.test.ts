/** One search finds every way of writing a word; words that differ stay apart. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { searchText } from "@/lib/search-text";

describe("searchText", () => {
  it.each([
    { label: "composed accents", a: "Calibración", b: "calibracion" },
    { label: "decomposed accents", a: "Calibración".normalize("NFD"), b: "CALIBRACIÓN" },
    { label: "a typographic apostrophe", a: "Can’t", b: "can't" },
    { label: "a sharp s", a: "Straße", b: "STRASSE" },
  ])("reads $label alike", ({ a, b }) => {
    expect(searchText(a)).toBe(searchText(b));
  });

  it.each([
    ["が", "か"],
    ["C++", "C"],
  ])("keeps %s apart from %s", (a, b) => {
    expect(searchText(a)).not.toBe(searchText(b));
  });
});
