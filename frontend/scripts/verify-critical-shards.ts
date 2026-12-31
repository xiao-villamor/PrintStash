import { readFileSync } from "node:fs";
import { browserTargets } from "../tests/critical-reporter.ts";

const passed = new Set<string>();
for (const path of process.argv.slice(2)) {
  const labels: unknown = JSON.parse(readFileSync(path, "utf8"));
  if (!Array.isArray(labels)) throw new Error(`Invalid critical results in ${path}`);
  for (const label of labels) passed.add(label);
}
for (const { label } of browserTargets("playwright.real.config.ts")) {
  if (!passed.has(label)) {
    console.error(`Missing critical pass for ${label}`);
    process.exitCode = 1;
  }
}
