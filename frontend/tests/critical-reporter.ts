import { writeFileSync } from "node:fs";
import { basename, dirname, resolve } from "node:path";
import type { ReporterDescription } from "@playwright/test";
import type { FullConfig, Reporter, TestCase, TestResult } from "@playwright/test/reporter";
import manifest from "../../critical-capabilities.json" with { type: "json" };

export function browserReporters(): ReporterDescription[] {
  const reporters: ReporterDescription[] = process.env.CI
    ? [["github"], ["html", { open: "never" }], ["./tests/server-log-reporter.ts"]]
    : [["list"]];
  if (process.env.PRINTSTASH_CRITICAL) reporters.push(["./tests/critical-reporter.ts"]);
  return reporters;
}

export function browserTargets(config: string, smoke = false) {
  return manifest.capabilities.flatMap(({ id, tests }) =>
    tests.flatMap((target) => {
      if (target.runtime !== "playwright" || !("config" in target) || target.config !== config) {
        return [];
      }
      if (smoke && !("prSmoke" in target && target.prSmoke)) return [];
      return [
        {
          label: `${id}: ${target.path} · ${target.title}`,
          path: target.path,
          title: target.title,
        },
      ];
    }),
  );
}

export type BrowserCase = Pick<TestCase, "title" | "expectedStatus"> & {
  location: Pick<TestCase["location"], "file">;
  results: readonly Pick<TestResult, "status">[];
};

function passed(test: BrowserCase) {
  return (
    test.expectedStatus === "passed" &&
    test.results.length > 0 &&
    test.results.every((result) => result.status === "passed")
  );
}

export default class CriticalReporter implements Reporter {
  private required = new Map<string, BrowserCase[]>();

  onBegin(config: Pick<FullConfig, "configFile">, suite: { allTests(): BrowserCase[] }) {
    const file = config.configFile;
    if (!file) return;
    const tests = suite.allTests();
    const smoke = process.env.PRINTSTASH_CRITICAL === "pr-smoke";
    for (const target of browserTargets(basename(file), smoke)) {
      const path = resolve(dirname(file), "..", target.path);
      this.required.set(
        target.label,
        tests.filter((test) => test.location.file === path && test.title === target.title),
      );
    }
  }

  async onEnd() {
    if (!this.required.size) {
      console.error(
        "No mandatory browser tests for this configuration. Check critical-capabilities.json.",
      );
      return { status: "failed" as const };
    }
    const shard =
      process.env.PRINTSTASH_CRITICAL === "shard"
        ? process.env.PRINTSTASH_CRITICAL_SHARD
        : undefined;
    const evidence = [];
    let failed = false;
    for (const [label, tests] of this.required) {
      if (shard && tests.length === 0) continue;
      if (tests.length && tests.every(passed)) evidence.push(label);
      else {
        failed = true;
        console.error(`Missing critical pass for ${label}`);
      }
    }
    if (failed) return { status: "failed" as const };
    if (shard) writeFileSync(shard, JSON.stringify(evidence), { flag: "wx" });
  }
}
