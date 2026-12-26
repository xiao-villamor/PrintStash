#!/usr/bin/env node
/**
 * The frontend coverage gate: a minimum per area of the tree.
 *
 * Two things this replaces. First, `thresholds` in vite.config.ts, which can only
 * enforce a lower bound. Improvements above a floor are reported for maintenance
 * without failing an otherwise healthy run.
 *
 * Second, and more importantly: that config measured `src/lib/**` and nothing else.
 * 1,639 of the app's 8,530 statements. It reported 86% and CI never ran it at all —
 * there was no coverage step in the frontend job. So the widened include here drops
 * the headline number from 86% to 36%, and none of that drop is a regression. It is
 * the 6,053 statements of `src/components/**` that were never in the picture.
 *
 * Those component numbers are low for a real reason as well as a bad one. The real
 * one: the route-level behaviour of this app is covered by Playwright — `tests/e2e/`
 * against a mock API and `tests/e2e-real/` against a live backend — and v8 coverage
 * of a vitest run cannot see a single line of it. So a low number on `src/pages/**`
 * does not mean the pages are untested; it means they are not tested *here*. The bad
 * reason is everything else, and the floors below are how that shrinks.
 *
 * Usage: `pnpm coverage` (measures, then runs this). Reads the `json-summary`
 * reporter's output, so a stale or missing report is an error, never a pass.
 */

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, matchesGlob, relative } from "node:path";

const ROOT = new URL("..", import.meta.url).pathname;

/**
 * Report a meaningful gain of roughly three statements' worth of coverage.
 */
const slackFor = (totalStatements) => Math.max(0.5, 300 / Math.max(1, totalStatements));

/**
 * One entry per vitest run that writes a coverage report. `areas` are prefixes
 * relative to the suite's own directory; every measured file must fall under exactly
 * one of them, so a new top-level directory fails the gate until it is given a floor
 * rather than silently averaging into someone else's.
 */
const SUITES = [
  {
    name: "app",
    summary: "coverage/coverage-summary.json",
    command: "pnpm test:coverage",
    total: { statements: 83.5, branches: 78.0 },
    areas: [
      // The tested core: formatters, stores, query hooks, the api client. This is
      // the area where a unit test is the right tier, so it carries the real floor.
      { prefix: "src/lib/", statements: 94.0, branches: 86.0 },
      // The bulk of the app, and where the remaining debt is. Route-level
      // behaviour is covered by Playwright, which v8 cannot see; component-level
      // behaviour is being brought up module by module.
      { prefix: "src/components/", statements: 80.1, branches: 75.8 },
      // Pages are exercised end-to-end by tests/e2e/*.spec.ts, which this cannot
      // see. The floor records what vitest reaches, not what is tested.
      { prefix: "src/pages/", statements: 88.8, branches: 82.2 },
      // Root-level wiring: the router shell and the layout. Rendered by every
      // Playwright spec, unit-tested by nothing.
      {
        prefix: "src/",
        directories: ["features", "locales", "routes", "types", "workers"],
        statements: 55.3,
        branches: 89.2,
      },
    ],
  },
  {
    name: "@printstash/domain",
    summary: "packages/domain/coverage/coverage-summary.json",
    command: "pnpm --filter @printstash/domain test:coverage",
    total: { statements: 94.5, branches: 91.7 },
    areas: [{ prefix: "src/", directories: [], statements: 94.5, branches: 91.7 }],
  },
  {
    // The primitives DESIGN.md requires every component to compose. Being the
    // shared layer is exactly why its coverage matters more than its size suggests:
    // one uncovered branch in `overlay.ts` is an uncovered branch in every dialog.
    // Branches sit below 98: Badge, Skeleton, PageContainer, EmptyState and
    // PageHeader keep their presentational optional-prop branches untested on
    // purpose, beside defensive null-ref guards no render can reach.
    name: "@printstash/ui",
    summary: "packages/ui/coverage/coverage-summary.json",
    command: "pnpm --filter @printstash/ui test:coverage",
    total: { statements: 98.5, branches: 97.0 },
    areas: [
      { prefix: "src/", directories: ["components", "lib"], statements: 98.5, branches: 97.0 },
    ],
  },
];

const METRICS = ["statements", "branches"];
const failures = [];
const improvements = [];

/** Newest mtime under a directory tree, for the staleness check. */
const sourceInventory = (suiteDir, suite) => {
  const eligible = new Set();
  const exclude = ["src/**/*.{test,spec}.{ts,tsx}", "src/**/__tests__/**", "src/**/*.d.ts"];
  if (suite.name === "app") exclude.push("src/generated/**", "src/test-support/**", "src/main.tsx");
  let newest = 0;
  const walk = (path) => {
    for (const entry of readdirSync(path, { withFileTypes: true })) {
      if (entry.name === "node_modules") continue;
      const child = join(path, entry.name);
      if (entry.isDirectory()) walk(child);
      else if (/\.(ts|tsx)$/.test(entry.name)) {
        newest = Math.max(newest, statSync(child).mtimeMs);
        const file = relative(suiteDir, child);
        if (!exclude.some((pattern) => matchesGlob(file, pattern))) eligible.add(file);
      }
    }
  };
  walk(join(suiteDir, "src"));
  return { newest, eligible };
};

function validMetric(value) {
  const { total, covered, pct, skipped = 0 } = value ?? {};
  if (
    !Number.isSafeInteger(total) ||
    !Number.isSafeInteger(covered) ||
    !Number.isSafeInteger(skipped) ||
    covered < 0 ||
    covered > total ||
    skipped < 0 ||
    skipped > total
  )
    return false;
  if (total === 0) return pct === 0 || pct === 100;
  return pct === Math.floor((100_000 * covered) / total / 10) / 100;
}

function reportProblem(total, files) {
  for (const metric of METRICS) {
    const summary = total?.[metric];
    if (!validMetric(summary)) return `invalid ${metric} for total`;
    if (summary.total === 0) return `no measurable ${metric}`;

    let count = 0;
    let covered = 0;
    let skipped = 0;
    for (const [path, entry] of files) {
      const value = entry?.[metric];
      if (!validMetric(value)) return `invalid ${metric} for ${path}`;
      count += value.total;
      covered += value.covered;
      skipped += value.skipped ?? 0;
    }
    if (
      count !== summary.total ||
      covered !== summary.covered ||
      skipped !== (summary.skipped ?? 0)
    ) {
      return `${metric} total does not match files`;
    }
  }
  return null;
}

for (const suite of SUITES) {
  const path = join(ROOT, suite.summary);
  if (!existsSync(path)) {
    failures.push(
      `${suite.name}: ${suite.summary} does not exist, so there is nothing to check ` +
        `coverage against. Run \`${suite.command}\` — or \`pnpm coverage\`, which ` +
        `runs every suite and then this gate.`,
    );
    continue;
  }

  const report = JSON.parse(readFileSync(path, "utf8"));
  const total = report.total;
  delete report.total;

  const suiteDir = join(ROOT, suite.summary.replace(/coverage\/coverage-summary\.json$/, ""));
  const suitePrefix = suiteDir.endsWith("/") ? suiteDir : `${suiteDir}/`;

  const files = Object.entries(report).map(([file, entry]) => [
    file.startsWith(suitePrefix) ? file.slice(suitePrefix.length) : file,
    entry,
  ]);
  if (files.length === 0) {
    failures.push(
      `${suite.name}: the report contains no files. An \`include\` that matches ` +
        `nothing reports 100% of zero, which passes every floor.`,
    );
    continue;
  }

  const reportAge = statSync(path).mtimeMs;
  const { newest, eligible } = sourceInventory(suiteDir, suite);
  if (newest > reportAge) {
    failures.push(
      `${suite.name}: a source file is newer than ${suite.summary}, so this gate ` +
        `would be judging a report that predates the change. Re-run \`pnpm coverage\`.`,
    );
  }

  const seen = new Set();
  const inventoryProblems = [];
  for (const [file] of files) {
    if (!eligible.has(file)) inventoryProblems.push(`unexpected coverage for ${file}`);
    else if (seen.has(file)) inventoryProblems.push(`duplicate coverage for ${file}`);
    else seen.add(file);
  }
  const missing = [...eligible].filter((file) => !seen.has(file));
  if (missing.length > 0)
    inventoryProblems.push(`missing coverage for ${missing.sort().join(", ")}`);
  if (inventoryProblems.length > 0) {
    for (const problem of inventoryProblems) {
      failures.push(`${suite.name}: ${problem}. Re-run \`${suite.command}\`.`);
    }
    continue;
  }

  const problem = reportProblem(total, files);
  if (problem) {
    failures.push(`${suite.name}: ${problem}`);
    continue;
  }

  const totalStatements = total.statements.total;
  const slack = slackFor(totalStatements);

  for (const metric of METRICS) {
    const floor = suite.total[metric];
    const measured = total[metric].pct;
    if (measured < floor) {
      failures.push(
        `${suite.name} total ${metric}: ${measured.toFixed(2)}% < ${floor}% floor. ` +
          `Open the HTML report for the uncovered lines.`,
      );
    } else if (measured >= floor + slack) {
      improvements.push(
        `${suite.name} total ${metric}: ${measured.toFixed(2)}% is clear of the ` +
          `${floor}% floor. Consider raising it during maintenance.`,
      );
    }
  }

  // Areas are checked longest-prefix-first so `src/lib/` wins over `src/`.
  const areas = [...suite.areas].sort((a, b) => b.prefix.length - a.prefix.length);
  const buckets = new Map(
    areas.map((area) => [area.prefix, { statements: [0, 0], branches: [0, 0] }]),
  );
  for (const [relative, entry] of files) {
    const area = areas.find((candidate) => {
      if (!relative.startsWith(candidate.prefix)) return false;
      if (candidate.prefix !== "src/") return true;
      const [name, child] = relative.slice(candidate.prefix.length).split("/", 2);
      return child === undefined || candidate.directories.includes(name);
    });
    if (!area) {
      failures.push(
        `${suite.name}: unclassified coverage area for ${relative}. ` +
          `Declare a floor or list the directory in the src/ aggregate in scripts/coverage-gate.mjs.`,
      );
      continue;
    }
    const bucket = buckets.get(area.prefix);
    for (const metric of METRICS) {
      bucket[metric][0] += entry[metric].covered;
      bucket[metric][1] += entry[metric].total;
    }
  }

  for (const area of areas) {
    const bucket = buckets.get(area.prefix);
    const areaSlack = slackFor(bucket.statements[1]);
    for (const metric of METRICS) {
      const [covered, count] = bucket[metric];
      if (count === 0) {
        if (metric === "statements") {
          failures.push(`${suite.name} ${area.prefix}: no measurable statements`);
        }
        continue;
      }
      const measured = (100 * covered) / count;
      const floor = area[metric];
      if (measured < floor) {
        failures.push(
          `${suite.name} ${area.prefix} ${metric}: ${measured.toFixed(2)}% < ${floor}% floor.`,
        );
      } else if (measured >= floor + areaSlack) {
        improvements.push(
          `${suite.name} ${area.prefix} ${metric}: ${measured.toFixed(2)}% is clear of ` +
            `the ${floor}% floor. Consider raising it during maintenance.`,
        );
      }
    }
  }

  const width = Math.max(...METRICS.map((metric) => metric.length));
  const line = METRICS.map(
    (metric) => `${metric.padEnd(width)} ${total[metric].pct.toFixed(2).padStart(6)}%`,
  ).join("   ");
  console.log(`${suite.name.padEnd(20)} ${line}`);
}

if (failures.length > 0) {
  console.error(`\ncoverage gate: ${failures.length} problem(s)\n`);
  for (const failure of failures) console.error(`  - ${failure}`);
  console.error("");
  process.exit(1);
}

if (improvements.length > 0) {
  console.log("\ncoverage improvements to review during maintenance:");
  for (const improvement of improvements) console.log(`  - ${improvement}`);
}

console.log("\ncoverage gate: every floor held.");
