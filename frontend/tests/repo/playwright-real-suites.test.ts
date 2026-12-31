// A real-backend suite with its own Playwright config starts the backend it
// needs. The general real suite scans all of tests/e2e-real, so it must ignore
// each of those folders, or their specs run against the wrong backend and their
// failed sign-ins spend the shared login limit of the tests around them.
// @vitest-environment node
import { readFileSync, readdirSync } from "node:fs";
import { describe, expect, it } from "vitest";

const configs = readdirSync(process.cwd()).filter((name) =>
  /^playwright\..+\.config\.ts$/.test(name),
);
const read = (name: string) => readFileSync(`${process.cwd()}/${name}`, "utf8");

function ownedFolders(): string[] {
  const folders = configs
    .filter((name) => name !== "playwright.real.config.ts")
    .flatMap((name) => {
      const source = read(name);
      const directory = /testDir: "\.\/tests\/e2e-real\/([a-z-]+)"/.exec(source)?.[1];
      const matched = /testMatch: "([a-z-]+)\/\*\*\/\*\.spec\.ts"/.exec(source)?.[1];
      return [directory, matched].filter((folder) => folder !== undefined);
    });
  return [...new Set(folders)].sort();
}

describe("real-backend Playwright suites", () => {
  it("finds the folders that own their configuration", () => {
    expect(ownedFolders()).toContain("mcp-oauth");
  });

  it.each(["harness", "installations"])("runs every %s test of the pull request", (folder) => {
    const specs = readdirSync(`${process.cwd()}/tests/e2e-real/${folder}`).filter((name) =>
      name.endsWith(".spec.ts"),
    );
    const omitted = specs.filter((name) =>
      /\.(?:skip|fixme)\b/.test(read(`tests/e2e-real/${folder}/${name}`)),
    );

    expect(specs).not.toEqual([]);
    expect(omitted, "Playwright exits with 0 when a test is omitted").toEqual([]);
  });

  it.each(ownedFolders())("keeps %s out of the general real suite", (folder) => {
    expect(read("playwright.real.config.ts")).toContain(`"${folder}/**/*.spec.ts"`);
  });
});
