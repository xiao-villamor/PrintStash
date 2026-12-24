/** A green Playwright process must include a passing result for each required browser test. */
import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import CriticalReporter, { type BrowserCase, browserTargets } from "../critical-reporter";

const projects: string[] = [];
afterAll(() => {
  for (const root of projects) rmSync(root, { recursive: true, force: true });
});

function run(source: string, lane: string) {
  const root = mkdtempSync(join(tmpdir(), "printstash-critical-"));
  projects.push(root);
  const cwd = join(root, "frontend");
  mkdirSync(join(cwd, "tests"), { recursive: true });
  symlinkSync(resolve("node_modules"), join(cwd, "node_modules"), "junction");
  copyFileSync(resolve("tests/critical-reporter.ts"), join(cwd, "tests/critical-reporter.ts"));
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
  const shard = join(root, "shard.json");
  const result = spawnSync(
    process.execPath,
    [resolve("node_modules/@playwright/test/cli.js"), "test", "--config", config],
    {
      cwd,
      encoding: "utf8",
      env: { ...process.env, CI: "", PRINTSTASH_CRITICAL: lane, PRINTSTASH_CRITICAL_SHARD: shard },
    },
  );
  return { status: result.status, output: result.stdout + result.stderr, shard };
}

describe("Playwright exit status", () => {
  describe.each([
    {
      name: "release with extra cases",
      lane: "release",
      source: 'test("@critical restore", () => {}); test("@critical extra", () => {});',
      status: 0,
      diagnostic: "3 passed",
    },
    {
      name: "PR with the mandatory smoke test",
      lane: "pr-smoke",
      source: 'test("@critical restore", () => {});',
      status: 0,
      diagnostic: "2 passed",
    },
    {
      name: "PR with a near match only",
      lane: "pr-smoke",
      source: 'test("@critical restored", () => {});',
      status: 1,
      diagnostic: "restore: frontend/tests/flow.spec.ts · @critical restore",
    },
    {
      name: "shard with one of two requirements",
      lane: "shard",
      source: 'test("@critical restore", () => {});',
      status: 0,
      diagnostic: "2 passed",
    },
  ])("$name", ({ lane, source, status, diagnostic }) => {
    let result: ReturnType<typeof run>;
    beforeAll(() => {
      result = run(source, lane);
    });

    it("propagates the required result", () => {
      expect(result.status).toBe(status);
    });

    it("reports the observed tests", () => {
      expect(result.output).toContain(diagnostic);
      const evidence = existsSync(result.shard)
        ? JSON.parse(readFileSync(result.shard, "utf8"))
        : undefined;
      expect(evidence).toEqual(
        lane === "shard" ? ["restore: frontend/tests/flow.spec.ts · @critical restore"] : undefined,
      );
    });
  });
});

const configFile = resolve("playwright.real.config.ts");
const targets = browserTargets("playwright.real.config.ts");
const smoke = browserTargets("playwright.real.config.ts", true);
type Target = (typeof targets)[number];

function observed(target: Target): BrowserCase {
  return {
    title: target.title,
    location: { file: resolve("..", target.path) },
    expectedStatus: "passed",
    results: [{ status: "passed" }],
  };
}

function report(tests: BrowserCase[], lane: string, file?: string) {
  vi.stubEnv("PRINTSTASH_CRITICAL", lane);
  vi.stubEnv("PRINTSTASH_CRITICAL_SHARD", file);
  const reporter = new CriticalReporter();
  reporter.onBegin({ configFile }, { allTests: () => tests });
  return reporter.onEnd();
}

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

describe("critical browser results", () => {
  it("limits the PR check to mandatory smoke tests", async () => {
    expect(smoke.length).toBeGreaterThan(0);
    expect(smoke.length).toBeLessThan(targets.length);
    await expect(report(smoke.map(observed), "pr-smoke")).resolves.toBeUndefined();
  });

  it.each(["printer-camera-browser", "printer-revision-delivery"])(
    "requires the actual PR result for %s",
    async (id) => {
      const error = vi.spyOn(console, "error").mockImplementation(() => {});
      const rest = smoke.filter((item) => !item.label.startsWith(`${id}:`));
      await expect(report(rest.map(observed), "pr-smoke")).resolves.toEqual({ status: "failed" });
      expect(error).toHaveBeenCalledWith(
        expect.stringContaining(`Missing critical pass for ${id}:`),
      );
    },
  );

  it.each([
    { label: "renamed", change: { title: "renamed" } },
    { label: "skipped", change: { expectedStatus: "skipped", results: [{ status: "skipped" }] } },
    { label: "missing result", change: { results: [] } },
    { label: "failed attempt", change: { results: [{ status: "failed" }, { status: "passed" }] } },
  ] as const)("rejects a $label requirement", async ({ change }) => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const tests = smoke.map(observed);
    tests[0] = { ...tests[0], ...change };
    await expect(report(tests, "pr-smoke")).resolves.toEqual({ status: "failed" });
    expect(error).toHaveBeenCalledWith(`Missing critical pass for ${smoke[0].label}`);
  });
});

describe("critical shard verification", () => {
  function verify(...groups: string[]) {
    return spawnSync(process.execPath, ["scripts/verify-critical-shards.ts", ...groups], {
      encoding: "utf8",
    });
  }

  async function shard(group: Target[]) {
    const root = mkdtempSync(join(tmpdir(), "printstash-shard-"));
    projects.push(root);
    const file = join(root, "shard.json");
    await expect(report(group.map(observed), "shard", file)).resolves.toBeUndefined();
    return file;
  }

  it("combines passing test identities across shards", async () => {
    const combined = verify(await shard(targets.slice(0, 1)), await shard(targets.slice(1)));
    expect(combined.status).toBe(0);
    expect(combined.stderr).toBe("");
  });

  it("reports the case no shard ran", async () => {
    const combined = verify(await shard(targets.slice(1)));
    expect(combined.status).toBe(1);
    expect(combined.stderr).toContain(`Missing critical pass for ${targets[0].label}`);
  });
});
