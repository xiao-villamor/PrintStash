/** test:changed must distinguish verified changes, empty runs and real Vitest failures. */
import { execFileSync, spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { devNull, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { describe, expect, it, onTestFinished } from "vitest";
import { scripts } from "../../package.json";

const hint = "pnpm exec vitest run <test-file>";

function repository() {
  const cwd = mkdtempSync(join(tmpdir(), "printstash-changed-"));
  onTestFinished(() => rmSync(cwd, { recursive: true, force: true }));
  // A Git hook can export the invoking checkout's index and work tree.
  const env = {
    ...Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith("GIT_"))),
    GIT_CONFIG_GLOBAL: devNull,
    GIT_CONFIG_NOSYSTEM: "1",
  };
  const git = (...args: string[]) => execFileSync("git", args, { cwd, env });
  const write = (file: string, text: string) => writeFileSync(join(cwd, file), text);
  const commit = () => {
    git("add", ".");
    git("commit", "-qm", "fixture");
  };

  git("init", "-q");
  git("config", "user.name", "Vitest fixture");
  git("config", "user.email", "fixture@example.invalid");
  symlinkSync(resolve("node_modules"), join(cwd, "node_modules"), "junction");
  write(".gitignore", "node_modules\n");
  mkdirSync(join(cwd, "tests"));
  const reporter = "tests/changed-tests-reporter.ts";
  copyFileSync(resolve(reporter), join(cwd, reporter));
  write(
    "package.json",
    JSON.stringify({ type: "module", scripts: { "test:changed": scripts["test:changed"] } }),
  );
  write("value.ts", "export const value = 0;");
  write(
    "value.test.ts",
    `
    import { describe, it, expect } from "vitest";
    import { value } from "./value";
    describe("nested", () => {
      it("reads one", () => expect(value).toBe(1));
      it.skip("later", () => {});
      it.todo("future");
    });
  `,
  );
  commit();

  function run(...args: string[]) {
    const result = spawnSync("pnpm", ["--silent", "test:changed", ...args], {
      cwd,
      env,
      encoding: "utf8",
    });
    if (result.error) throw result.error;
    return { status: result.status, output: result.stdout + result.stderr };
  }
  return { write, commit, run };
}

describe("changed test command", () => {
  it.each([
    { scenario: "a clean tree", edit: null, args: [] },
    { scenario: "documentation only", edit: ["README.md", "updated"], args: [] },
    {
      scenario: "no matching name",
      edit: ["value.ts", "export const value = 1;"],
      args: ["-t", "missing"],
    },
    {
      scenario: "only skipped or todo tests",
      edit: [
        "value.test.ts",
        'import { it } from "vitest"; it.skip("later", () => {}); it.todo("future");',
      ],
      args: [],
    },
  ])("reports an empty run for $scenario", ({ edit, args }) => {
    const repo = repository();
    if (edit) repo.write(edit[0], edit[1]);
    const result = repo.run(...args);
    expect(result).toMatchObject({ status: 2, output: expect.stringContaining(hint) });
    expect(result.output).not.toContain("exiting with code 0");
  });

  it("accepts a passing related test alongside skipped cases", () => {
    const repo = repository();
    repo.write("value.ts", "export const value = 1;");
    const result = repo.run();
    expect(result).toMatchObject({ status: 0 });
    expect(result.output).not.toContain(hint);
  });

  it("respects a named test in a path changed since a Git reference", () => {
    const repo = repository();
    repo.write("value.ts", "export const value = 1;");
    repo.write("other.test.ts", 'throw new Error("wrong file");');
    repo.write(
      "value.test.ts",
      'import { it } from "vitest"; it("included", () => {}); it("excluded", () => { throw Error("wrong name"); });',
    );
    repo.commit();
    const result = repo.run("HEAD~1", "value.test.ts", "-t", "included");
    expect(result).toMatchObject({ status: 0 });
  });

  it.each([
    ["assertion", "export const value = 2;", "AssertionError"],
    ["collection", 'throw new Error("collection broke");', "collection broke"],
  ])("preserves a real %s failure", (_kind, source, message) => {
    const repo = repository();
    repo.write("value.ts", source);
    const result = repo.run();
    expect(result).toMatchObject({ status: 1 });
    expect(result.output).toContain(message);
    expect(result.output).not.toContain(hint);
  });
});
