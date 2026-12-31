/**
 * Older releases saved fewer fields. Only a literal false for a known field
 * can hide metadata, so new fields remain visible across upgrades.
 */
import { describe, expect, it } from "vitest";
import { DEFAULT_METADATA_PREFERENCES, parseMetadataPreferences } from "../metadata-preferences";

describe("parseMetadataPreferences", () => {
  it("hides only known fields explicitly set to false", () => {
    const raw = JSON.stringify({
      walls: false,
      supports: "false",
      material: 0,
      infill: null,
      extra: false,
    });
    expect(parseMetadataPreferences(raw)).toEqual({
      ...DEFAULT_METADATA_PREFERENCES,
      walls: false,
    });
  });

  it.each([
    { label: "absent", raw: null },
    { label: "empty", raw: "" },
    { label: "malformed", raw: "{" },
    { label: "null", raw: "null" },
    { label: "number", raw: "5" },
    { label: "array", raw: "[false]" },
  ])("returns independent defaults for $label input", ({ raw }) => {
    const prefs = parseMetadataPreferences(raw);
    expect(prefs).toEqual(DEFAULT_METADATA_PREFERENCES);
    expect(prefs).not.toBe(DEFAULT_METADATA_PREFERENCES);
  });
});
