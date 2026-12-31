/**
 * Library return links preserve the account key format and encode collection paths
 * as a single query value. Invalid preferences should only lose the affected field.
 */
import { describe, expect, it } from "vitest";
import {
  parseLastCollection,
  parseLastView,
  vaultHref,
  vaultLocationKeys,
} from "../last-collection";

describe("vaultLocationKeys", () => {
  it.each([
    {
      label: "legacy",
      userId: undefined,
      collection: "printstash.last.collection",
      view: "printstash.last.view",
    },
    {
      label: "zero",
      userId: 0,
      collection: "printstash.last.collection.0",
      view: "printstash.last.view.0",
    },
    {
      label: "account",
      userId: 42,
      collection: "printstash.last.collection.42",
      view: "printstash.last.view.42",
    },
  ])("preserves the $label keys", ({ userId, collection, view }) => {
    expect(vaultLocationKeys(userId)).toEqual({ collection, view });
  });
});

describe("parseLastCollection", () => {
  it.each([
    { label: "missing", raw: null, expected: null },
    { label: "root", raw: "", expected: null },
    { label: "nested", raw: "Parts/Cable Clips", expected: "Parts/Cable Clips" },
    { label: "surrogate pair", raw: "🛠", expected: "🛠" },
    { label: "lone surrogate", raw: "Parts/\uD800", expected: null },
  ])("decodes a $label path", ({ raw, expected }) => {
    expect(parseLastCollection(raw)).toBe(expected);
  });
});

describe("parseLastView", () => {
  it.each([
    { label: "documents", raw: "docs", expected: "docs" },
    { label: "grid", raw: "models", expected: "models" },
    { label: "removed tab", raw: "multipart", expected: "models" },
    { label: "unknown", raw: "unexpected", expected: "models" },
    { label: "missing", raw: null, expected: "models" },
  ])("decodes the $label view", ({ raw, expected }) => {
    expect(parseLastView(raw)).toBe(expected);
  });
});

describe("vaultHref", () => {
  it.each([
    { label: "root", path: null, view: null, href: "/" },
    { label: "corrupt path", path: "\uDFFF", view: "docs", href: "/?v=docs" },
    { label: "unknown tab", path: "Parts", view: "docs&c=Other", href: "/?c=Parts" },
    { label: "documents", path: null, view: "docs", href: "/?v=docs" },
    {
      label: "nested collection",
      path: "Parts/Cable Clips",
      view: "models",
      href: "/?c=Parts%2FCable%20Clips",
    },
    {
      label: "reserved characters",
      path: "A&B#%+?",
      view: "docs",
      href: "/?c=A%26B%23%25%2B%3F&v=docs",
    },
  ])("builds the return link for $label", ({ path, view, href }) => {
    expect(vaultHref(path, view)).toBe(href);
  });
});
