/** Each catalog a view loads on demand is complete in every language. */
// @vitest-environment node
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { SUPPORTED_LOCALES } from "@/lib/locale";

const DIRECTORIES = [
  "src/components/settings/lost-credentials/messages",
  "src/components/settings/notification-targets/messages",
  "src/components/settings/snapshot-retention/messages",
  "src/components/settings/snapshots/messages",
  "src/components/settings/telegram/messages",
  "src/features/inventory/messages",
  "src/features/printers/bambu/messages",
  "src/features/printers/bed/messages",
  "src/features/printers/care/messages",
  "src/features/printers/failure-alerts/messages",
  "src/features/printers/objects/messages",
  "src/features/printers/observed/messages",
];
const CATALOGS = DIRECTORIES.flatMap((directory) =>
  SUPPORTED_LOCALES.map((locale) => ({ directory, locale })),
);

function catalog(directory: string, locale: string): Record<string, string> {
  return JSON.parse(readFileSync(join(directory, `${locale}.json`), "utf8"));
}

function parameters(directory: string, locale: string): [string, string[]][] {
  return Object.entries(catalog(directory, locale)).map(([key, message]) => [
    key,
    [...message.matchAll(/\{(\w+)\}/g)].map((match) => match[1]!).sort(),
  ]);
}

describe("feature messages", () => {
  it.each(DIRECTORIES)("has one file per supported locale in %s", (directory) => {
    expect(readdirSync(directory).sort()).toEqual(
      SUPPORTED_LOCALES.map((locale) => `${locale}.json`).sort(),
    );
  });

  it.each(CATALOGS)("has the English keys in $locale of $directory", ({ directory, locale }) => {
    expect(Object.keys(catalog(directory, locale))).toEqual(Object.keys(catalog(directory, "en")));
  });

  it.each(CATALOGS)("keeps every parameter in $locale of $directory", ({ directory, locale }) => {
    expect(parameters(directory, locale)).toEqual(parameters(directory, "en"));
  });

  it.each(CATALOGS)("has no unfinished text in $locale of $directory", ({ directory, locale }) => {
    const unfinished = Object.values(catalog(directory, locale)).filter(
      (text) => !text.trim() || /TODO\([^)]+\):/.test(text),
    );
    expect(unfinished).toEqual([]);
  });
});
