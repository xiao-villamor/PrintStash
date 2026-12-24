/** Coverage floors reject regressions while reporting gains for maintenance. */
import { spawnSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterEach, describe, expect, test } from "vitest";

const roots: string[] = [];

afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
});

function coverage(total: number, percent: number) {
  const metric = {
    total,
    covered: (total * percent) / 100,
    skipped: 0,
    pct: total === 0 ? 100 : percent,
  };
  return { statements: metric, branches: metric };
}

function runGate(
  appPercent: number,
  { omitted, includeExcluded }: { omitted?: string; includeExcluded?: boolean } = {},
) {
  const root = mkdtempSync(join(tmpdir(), "printstash-coverage-gate-"));
  roots.push(root);
  mkdirSync(join(root, "scripts"));
  copyFileSync(resolve("scripts/coverage-gate.mjs"), join(root, "scripts/coverage-gate.mjs"));

  const suites = [
    [
      "",
      appPercent,
      [
        "src/lib/a.ts",
        "src/lib/b.ts",
        "src/components/card.tsx",
        "src/pages/home.tsx",
        "src/root.tsx",
        "src/types.ts",
      ],
    ],
    ["packages/domain/", 100, ["src/a.ts", "src/generated/b.ts"]],
    ["packages/ui/", 100, ["src/a.ts", "src/main.tsx"]],
  ] as const;
  for (const [prefix, percent, sources] of suites) {
    const suiteRoot = join(root, prefix);
    const reportPath = join(suiteRoot, "coverage/coverage-summary.json");
    mkdirSync(dirname(reportPath), { recursive: true });
    const files: Record<string, ReturnType<typeof coverage>> = {};
    let count = 0;
    for (const path of sources) {
      const source = join(suiteRoot, path);
      mkdirSync(dirname(source), { recursive: true });
      const types = path === "src/types.ts";
      writeFileSync(
        source,
        types ? "export type Example = boolean;" : "export const example = true;",
      );
      if (prefix + path === omitted) continue;
      const entry = coverage(types ? 0 : 100, percent);
      files[source] = entry;
      count += entry.statements.total;
    }
    if (includeExcluded) {
      const excluded = [
        "src/example.test.ts",
        "src/nested/example.spec.tsx",
        "src/nested/__tests__/helper.ts",
        "src/example.d.ts",
        "src/example.js",
      ];
      if (!prefix)
        excluded.push("src/generated/api.ts", "src/test-support/setup.tsx", "src/main.tsx");
      for (const path of excluded) {
        const source = join(suiteRoot, path);
        mkdirSync(dirname(source), { recursive: true });
        writeFileSync(source, "");
      }
    }
    writeFileSync(reportPath, JSON.stringify({ total: coverage(count, percent), ...files }));
  }

  const result = spawnSync(process.execPath, [join(root, "scripts/coverage-gate.mjs")], {
    encoding: "utf8",
  });
  return { status: result.status, output: result.stdout + result.stderr };
}

describe("coverage floors", () => {
  test("coverage improvement stays green", () => {
    const result = runGate(100);
    expect(result.status).toBe(0);
    expect(result.output).toContain("coverage improvements to review during maintenance");
  });

  test("accepts configured exclusions", () => {
    const result = runGate(100, { includeExcluded: true });

    expect(result.status).toBe(0);
  });

  test.each([
    ["app", "", "src/lib/a.ts"],
    ["app", "", "src/components/card.tsx"],
    ["app", "", "src/pages/home.tsx"],
    ["app", "", "src/root.tsx"],
    ["app", "", "src/types.ts"],
    ["@printstash/domain", "packages/domain/", "src/generated/b.ts"],
    ["@printstash/ui", "packages/ui/", "src/main.tsx"],
  ])("%s rejects missing evidence at %s%s despite recomputed totals", (suite, prefix, path) => {
    const result = runGate(100, { omitted: prefix + path });

    expect(result.status).toBe(1);
    expect(result.output).toContain(`${suite}: missing coverage for ${path}`);
  });

  test("coverage regression fails", () => {
    const result = runGate(80);
    expect(result.status).toBe(1);
    expect(result.output).toContain("app total statements: 80.00% < 83.5% floor");
  });
});
