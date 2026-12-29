/** The catalog the printer pages load on demand is complete in every language. */
// @vitest-environment node
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { SUPPORTED_LOCALES } from "@/lib/locale";

const directory = "src/features/printers/observed/messages";

function catalog(locale: string): Record<string, string> {
  return JSON.parse(readFileSync(join(directory, `${locale}.json`), "utf8"));
}

function parameters(message: string): string[] {
  return [...message.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
}

const english = catalog("en");

describe("observed messages", () => {
  it("has one file per supported locale", () => {
    expect(readdirSync(directory).sort()).toEqual(
      SUPPORTED_LOCALES.map((locale) => `${locale}.json`).sort(),
    );
  });

  it.each(SUPPORTED_LOCALES)("has the English keys in %s", (locale) => {
    expect(Object.keys(catalog(locale))).toEqual(Object.keys(english));
  });

  it.each(SUPPORTED_LOCALES)("keeps every parameter in %s", (locale) => {
    const own = Object.entries(catalog(locale)).map(([key, text]) => [key, parameters(text)]);
    expect(own).toEqual(Object.entries(english).map(([key, text]) => [key, parameters(text)]));
  });

  it.each(SUPPORTED_LOCALES)("has no draft or empty text in %s", (locale) => {
    const unfinished = Object.values(catalog(locale)).filter(
      (text) => !text.trim() || /TODO\([^)]+\):/.test(text),
    );
    expect(unfinished).toEqual([]);
  });
});
