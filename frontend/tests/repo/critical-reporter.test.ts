/** A green Playwright process must include a passing result for each required browser test. */
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

const projects: string[] = [];
afterAll(() => {
  for (const root of projects) rmSync(root, { recursive: true, force: true });
});

function run(source: string, lane = "release") {
  const root = mkdtempSync(join(tmpdir(), "printstash-critical-"));
  projects.push(root);
  const cwd = join(root, "frontend");
  mkdirSync(join(cwd, "tests"), { recursive: true });
  symlinkSync(resolve("node_modules"), join(cwd, "node_modules"), "junction");
  copyFileSync(resolve("tests/critical-reporter.ts"), join(cwd, "tests/critical-reporter.ts"));
  mkdirSync(join(cwd, "scripts"));
  copyFileSync(
    resolve("scripts/verify-critical-shards.ts"),
    join(cwd, "scripts/verify-critical-shards.ts"),
  );
  const file = join(root, "shard.json");
  const config = "playwright.real.config.ts";
  const required = {
    runtime: "playwright",
    config,
    path: "frontend/tests/flow.spec.ts",
    title: "@critical restore",
    prSmoke: true,
  };
  writeFileSync(
    join(root, "critical-capabilities.json"),
    JSON.stringify({
      capabilities: [
        {
          id: "restore",
          tests: [
            required,
            {
              runtime: "pytest",
              path: "backend/tests/flow.py",
              node: "TestRestore::test_remote",
              suites: ["services-remote-storage"],
              required_variants: { "services-remote-storage": { provider: ["nextcloud", "sftp"] } },
            },
            { ...required, config: "other.ts", title: "@critical other" },
            { ...required, prSmoke: false, title: "@critical extra" },
          ],
        },
      ],
    }),
  );
  writeFileSync(
    join(cwd, config),
    `import { browserReporters } from "./tests/critical-reporter"; export default { reporter: browserReporters() };`,
  );
  writeFileSync(
    join(cwd, "tests/flow.spec.ts"),
    `
    const {test} = require("@playwright/test");
    test("other", () => {});
    ${source}
  `,
  );
  const result = spawnSync(
    process.execPath,
    [resolve("node_modules/@playwright/test/cli.js"), "test", "--config", config],
    {
      cwd,
      encoding: "utf8",
      env: { ...process.env, CI: "", PRINTSTASH_CRITICAL: lane, PRINTSTASH_CRITICAL_SHARD: file },
    },
  );
  return { status: result.status, output: result.stdout + result.stderr, file, cwd };
}

describe("critical browser results", () => {
  it("accepts a required pass alongside extra cases", () => {
    const result = run('test("@critical restore", () => {}); test("@critical extra", () => {});');
    expect(result.status).toBe(0);
    expect(result.output).toContain("3 passed");
  });

  it("limits the PR check to mandatory smoke tests", () => {
    const result = run('test("@critical restore", () => {});', "pr-smoke");
    expect(result.status).toBe(0);
    expect(result.output).toContain("2 passed");
  });

  it.each([
    { label: "renamed", source: 'test("@critical restored", () => {});' },
    { label: "skipped", source: 'test.skip("@critical restore", () => {});' },
  ])("rejects a $label requirement", ({ source }) => {
    const result = run(source, "pr-smoke");
    expect(result.output).toContain("restore: frontend/tests/flow.spec.ts");
    expect(result.status).toBe(1);
  });
});

describe("critical shard verification", () => {
  let extra: ReturnType<typeof run>;
  beforeAll(() => {
    extra = run('test("@critical extra", () => {});', "shard");
  });

  it("combines passing test identities across shards", () => {
    const first = run('test("@critical restore", () => {});', "shard");
    const combined = spawnSync(
      process.execPath,
      ["scripts/verify-critical-shards.ts", first.file, extra.file],
      { cwd: first.cwd },
    );
    expect([first.status, extra.status, combined.status]).toEqual([0, 0, 0]);
  });

  it("reports the case no shard ran", () => {
    const combined = spawnSync(
      process.execPath,
      ["scripts/verify-critical-shards.ts", extra.file],
      { cwd: extra.cwd, encoding: "utf8" },
    );
    expect(extra.status).toBe(0);
    expect(combined.status).toBe(1);
    expect(combined.stderr).toContain("restore: frontend/tests/flow.spec.ts · @critical restore");
  });
});
