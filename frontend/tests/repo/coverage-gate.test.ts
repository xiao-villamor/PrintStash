/** Coverage floors reject regressions while reporting gains for maintenance. */
// @vitest-environment node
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
  return coverageCounts(total, (total * percent) / 100);
}

function coverageCounts(total: number, covered: number) {
  const metric = {
    total,
    covered,
    skipped: 0,
    pct: total === 0 ? 100 : Math.floor((10000 * covered) / total) / 100,
  };
  return { statements: metric, branches: { ...metric } };
}

type Entry = ReturnType<typeof coverage>;

function runGate(
  appPercent: number,
  {
    omitted,
    relativePaths = [],
    extra,
    additional = [],
    includeExcluded,
    edit,
  }: {
    omitted?: string;
    relativePaths?: string[];
    additional?: { suite: string; path: string; entry: Entry }[];
    extra?: { suite: string; path: string };
    includeExcluded?: boolean;
    edit?: (prefix: string, total: Entry, files: Entry[]) => void;
  } = {},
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
    ["packages/domain/", 100, ["src/a.ts", "src/b.ts"]],
    ["packages/ui/", 100, ["src/a.ts", "src/main.tsx"]],
  ] as const;
  for (const [prefix, percent, sources] of suites) {
    const suiteRoot = join(root, prefix);
    const reportPath = join(suiteRoot, "coverage/coverage-summary.json");
    mkdirSync(dirname(reportPath), { recursive: true });
    const files: Record<string, Entry> = {};
    const entries = new Map<string, Entry>(
      sources.map((path) => [path, coverage(path === "src/types.ts" ? 0 : 100, percent)]),
    );
    for (const item of additional) {
      if (item.suite === prefix) entries.set(item.path, item.entry);
    }
    if (omitted?.startsWith(prefix + "src/")) {
      const path = omitted.slice(prefix.length);
      if (!entries.has(path)) entries.set(path, coverage(100, percent));
    }
    for (const [path, entry] of entries) {
      const source = join(suiteRoot, path);
      mkdirSync(dirname(source), { recursive: true });
      const types = entry.statements.total === 0;
      writeFileSync(
        source,
        types ? "export type Example = boolean;" : "export const example = true;",
      );
      if (prefix + path === omitted) continue;
      files[relativePaths.includes(path) ? path : source] = entry;
    }
    if (extra?.suite === prefix) files[extra.path] = coverage(100, 100);
    if (includeExcluded) {
      const excluded = [
        "src/example.test.ts",
        "src/lib/stale.test.ts",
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
    const metrics = Object.values(files).map((file) => file.statements);
    const count = metrics.reduce((sum, metric) => sum + metric.total, 0);
    const covered = metrics.reduce((sum, metric) => sum + metric.covered, 0);
    const total = coverageCounts(count, covered);
    edit?.(prefix, total, Object.values(files));
    writeFileSync(reportPath, JSON.stringify({ total, ...files }));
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

  test("accepts classified source trees", () => {
    const result = runGate(100, {
      additional: [
        ...["features", "locales", "routes", "types", "workers", "lib", "components", "pages"].map(
          (dir) => ({ suite: "", path: `src/${dir}/nested/file.ts`, entry: coverage(100, 100) }),
        ),
        ...["components", "lib"].map((dir) => ({
          suite: "packages/ui/",
          path: `src/${dir}/nested/file.ts`,
          entry: coverage(100, 100),
        })),
      ],
    });

    expect(result.status).toBe(0);
  });

  test.each([0, 100])("accepts a re-export with zero counts reported with percentage %i", (pct) => {
    const result = runGate(100, {
      edit(prefix, _total, files) {
        if (prefix) return;
        const empty = files.at(-1)!;
        empty.statements.pct = pct;
        empty.branches.pct = pct;
      },
    });
    expect(result.status).toBe(0);
  });

  test("accepts a measured area without branches", () => {
    const result = runGate(100, {
      edit(prefix, total, files) {
        if (prefix) return;
        files[3].branches = coverage(0, 100).branches;
        total.branches = coverage(400, 100).branches;
      },
    });

    expect(result.status).toBe(0);
  });

  test.each([
    ["src/lib/", [0, 1]],
    ["src/components/", [2]],
    ["src/pages/", [3]],
    ["src/", [4]],
  ] as const)("rejects an empty statement denominator in %s", (area, indexes) => {
    const result = runGate(100, {
      edit(prefix, total, files) {
        if (prefix) return;
        for (const index of indexes) Object.assign(files[index], coverage(0, 100));
        Object.assign(total, coverage(500 - 100 * indexes.length, 100));
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain(`app ${area}: no measurable statements`);
  });

  test("includes classified directories in the root floor", () => {
    const result = runGate(100, {
      additional: [{ suite: "", path: "src/features/nested/file.ts", entry: coverage(20, 0) }],
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain("app src/ branches: 83.33% < 89.2% floor");
  });

  test.each([
    ["app", "", "src/lib-new/nested/file.ts", 0],
    ["app", "", "src/features-new/file.ts", 100],
    ["@printstash/domain", "packages/domain/", "src/generated/file.ts", 0],
    ["@printstash/ui", "packages/ui/", "src/features/file.ts", 0],
  ] as const)(
    "%s rejects unclassified %s%s despite passing totals",
    (suite, target, path, percent) => {
      const result = runGate(100, {
        additional: [{ suite: target, path, entry: coverage(1, percent) }],
      });

      expect(result.status).toBe(1);
      expect(result.output).toContain(`${suite}: unclassified coverage area for ${path}`);
      expect(result.output).toContain("coverage gate: 1 problem(s)");
    },
  );

  test("accepts configured exclusions", () => {
    const result = runGate(100, { includeExcluded: true });

    expect(result.status).toBe(0);
  });

  test("accepts mixed path formats for distinct files", () => {
    const result = runGate(100, { relativePaths: ["src/lib/b.ts", "src/types.ts", "src/a.ts"] });

    expect(result.status).toBe(0);
  });

  test.each([
    ["app", "", "src/lib/b.ts", "duplicate"],
    ["app", "", "src/lib/deleted.ts", "unexpected"],
    ["app", "", "src/lib/stale.test.ts", "unexpected"],
    ["app", "", "src/lib/./b.ts", "unexpected"],
    ["@printstash/domain", "packages/domain/", "src/a.ts", "duplicate"],
    ["@printstash/domain", "packages/domain/", "src/deleted.ts", "unexpected"],
    ["@printstash/ui", "packages/ui/", "src/main.tsx", "duplicate"],
    ["@printstash/ui", "packages/ui/", "src/example.d.ts", "unexpected"],
  ])("%s rejects %s%s as %s coverage", (suite, target, path, reason) => {
    const result = runGate(100, {
      includeExcluded: true,
      extra: { suite: target, path },
      edit(prefix, total, files) {
        if (prefix || target) return;
        files[0].statements = coverage(100, 86).statements;
        total.statements = { total: 600, covered: 586, skipped: 0, pct: 97.66 };
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain(`${suite}: ${reason} coverage for ${path}. Re-run`);
  });

  test("reports both sides of a file substitution", () => {
    const result = runGate(100, {
      omitted: "src/lib/a.ts",
      extra: { suite: "", path: "src/lib/deleted.ts" },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain("app: missing coverage for src/lib/a.ts");
    expect(result.output).toContain("app: unexpected coverage for src/lib/deleted.ts");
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

  test.each([
    ["app", "", ["branches"]],
    ["@printstash/domain", "packages/domain/", ["statements"]],
    ["@printstash/ui", "packages/ui/", ["statements", "branches"]],
  ] as const)("%s rejects empty suite metrics", (suite, target, metrics) => {
    const result = runGate(100, {
      edit(prefix, total, files) {
        if (prefix !== target) return;
        for (const entry of [total, ...files]) {
          for (const metric of metrics) entry[metric] = coverage(0, 100)[metric];
        }
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain(`${suite}: no measurable ${metrics[0]}`);
  });

  test.each([
    ["missing metric", undefined],
    ["null metric", null],
    ["invented percentage without branches", { total: 0, covered: 0, skipped: 0, pct: 50 }],
    ["invalid skipped count", { total: 100, covered: 100, skipped: -1, pct: 100 }],
    ["negative count", { total: -1, covered: -1, pct: 100 }],
    ["fractional count", { total: 100, covered: 99.5, pct: 99.5 }],
    ["unsafe count", { total: 2 ** 53, covered: 2 ** 53, pct: 100 }],
    ["excess coverage", { total: 100, covered: 101, pct: 101 }],
    ["inflated percentage", { total: 100, covered: 99, pct: 100 }],
  ])("rejects invalid file evidence: %s", (_, value) => {
    const result = runGate(100, {
      edit(prefix, _total, files) {
        if (!prefix) Object.assign(files[0], { branches: value });
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain("app: invalid branches for src/lib/a.ts");
  });

  test("rejects inflated suite coverage", () => {
    const result = runGate(100, {
      edit(prefix, total, files) {
        if (prefix) return;
        files[0].statements = coverage(100, 99).statements;
        total.statements.covered = 499;
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain("app: invalid statements for total");
  });

  test.each([
    { total: 500, covered: 500, skipped: 1, pct: 100 },
    { total: 501, covered: 500, pct: 99.8 },
    { total: 500, covered: 499, pct: 99.8 },
  ])("rejects inconsistent suite sums $covered/$total", (counts) => {
    const result = runGate(100, {
      edit(prefix, total) {
        if (!prefix) Object.assign(total.branches, counts);
      },
    });

    expect(result.status).toBe(1);
    expect(result.output).toContain("app: branches total does not match files");
  });

  test("accepts truncated Istanbul percentages", () => {
    const result = runGate(100, {
      edit(prefix, total, files) {
        if (prefix) return;
        files[0].statements = { total: 101, covered: 98, skipped: 0, pct: 97.02 };
        total.statements = { total: 501, covered: 498, skipped: 0, pct: 99.4 };
      },
    });

    expect(result.status).toBe(0);
    expect(result.output).toContain("statements  99.40%");
  });

  test.each([
    [86, 97.2, "93.00"],
    [87, 97.4, "93.50"],
  ])(
    "checks the most specific area despite a passing suite at %i covered statements",
    (covered, suitePercent, areaPercent) => {
      const result = runGate(100, {
        edit(prefix, total, files) {
          if (prefix) return;
          files[0].statements = coverage(100, covered).statements;
          total.statements = coverage(500, suitePercent).statements;
        },
      });

      expect(result.status).toBe(1);
      expect(result.output).toContain(`app src/lib/ statements: ${areaPercent}% < 94% floor`);
    },
  );

  test("coverage regression fails", () => {
    const result = runGate(80);
    expect(result.status).toBe(1);
    expect(result.output).toContain("app total statements: 80.00% < 83.5% floor");
  });
});
