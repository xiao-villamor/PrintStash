import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import type { JSONReport } from "@playwright/test/reporter";
import { confirmReopening, journey, parseSeed, type Outcome } from "./library-journey.ts";

const frontend = join(import.meta.dirname, "..");
const root = join(frontend, "..");

function revision() {
  const git = (...args: string[]) =>
    execFileSync("git", args, {
      cwd: root,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
  if (git("status", "--porcelain", "--", "frontend", "backend", "browser-extension")) return;
  return git("rev-parse", "HEAD");
}

async function run(seed: number, minimal: boolean): Promise<Outcome> {
  const work = mkdtempSync(join(tmpdir(), "library-explore-"));
  const file = join(work, "result.json");
  try {
    const child = spawn(
      "unshare",
      [
        "-Urnpf",
        "--mount-proc",
        "--kill-child",
        "bash",
        "-ec",
        'ip link set lo up; test "$(ip -o link | wc -l)" = 1; exec "$@"',
        "playwright",
        process.execPath,
        fileURLToPath(import.meta.resolve("@playwright/test/cli")),
        "test",
        "-c",
        "playwright.explore.config.ts",
        "--trace=off",
        "--output",
        join(work, "results"),
      ],
      {
        cwd: frontend,
        stdio: "ignore",
        env: {
          PATH: process.env.PATH,
          HOME: work,
          TMPDIR: work,
          LANG: "C.UTF-8",
          TZ: "UTC",
          CI: "1",
          PLAYWRIGHT_BROWSERS_PATH:
            process.env.PLAYWRIGHT_BROWSERS_PATH ?? join(homedir(), ".cache/ms-playwright"),
          PLAYWRIGHT_REAL_DATA_DIR: join(work, "data"),
          PLAYWRIGHT_JSON_OUTPUT_FILE: file,
          VAULT_BGCODE_EXECUTABLE: "bgcode",
          OPENBLAS_NUM_THREADS: "1",
          LIBRARY_SEED: String(seed),
          LIBRARY_MINIMAL: minimal ? "1" : "0",
        },
      },
    );
    const cancel = () => child.kill("SIGKILL");
    process.once("SIGINT", cancel);
    process.once("SIGTERM", cancel);
    try {
      const [code] = await once(child, "close");
      if (!existsSync(file)) throw Error("isolation");
      const report: JSONReport = JSON.parse(readFileSync(file, "utf8"));
      const result = report.suites[0]?.suites?.[0]?.specs[0]?.tests[0]?.results[0];
      if (report.errors.length || !result) return "other";
      if (code === 0 && report.stats.expected === 1 && result.status === "passed") return "passed";
      if (
        code === 1 &&
        report.stats.unexpected === 1 &&
        result.status === "failed" &&
        result.errors.length === 1 &&
        result.steps?.some((step) => step.title === "Check cancelled dialog" && step.error)
      )
        return "reopened";
      return "other";
    } finally {
      process.off("SIGINT", cancel);
      process.off("SIGTERM", cancel);
    }
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

async function main() {
  const [value, mode, ...extra] = process.argv.slice(2);
  if (!value || extra.length || (mode !== undefined && mode !== "--minimal")) throw Error("usage");
  const seed = parseSeed(value);
  for (const name of [
    "backend/.env",
    "frontend/.env",
    "frontend/.env.local",
    "frontend/.env.development",
    "frontend/.env.development.local",
  ]) {
    if (existsSync(join(root, name))) throw Error("environment");
  }
  const sha = revision();
  const minimal = mode === "--minimal";
  const { delay, actions } = journey(seed, minimal);
  console.log(`Library seed ${seed}, ${delay} ms, ${actions.join(" → ")}`);
  const result = await run(seed, minimal);
  if (result === "passed") {
    console.log("Library exploration PASS");
    return;
  }
  process.exitCode = 1;
  if (result !== "reopened" || minimal || !sha) {
    console.error(`Library exploration FAIL (${result}). No proposal.`);
    return;
  }
  if (!(await confirmReopening(() => run(seed, true))) || revision() !== sha) {
    console.error("Unconfirmed reproduction or changed checkout. No proposal.");
    return;
  }
  const dir = join(root, "reports", "library-exploration");
  mkdirSync(dir, { recursive: true });
  const path = join(dir, `cancelled-dialog-${sha}.md`);
  if (!existsSync(path))
    writeFileSync(
      path,
      `# Library reopens a cancelled collection dialog

Base \`${sha}\`. From frontend run \`pnpm test:e2e:explore ${seed} --minimal\`.
Open a filtered collection link, dismiss creation with Escape and reload.
The G-code filter and collection must persist without reopening the dialog.
Three independent minimal runs failed at the same check.

Check existing issues and PRs before opening a branch. Follow APP-MAP → Library
and inspect resolveLibraryNavigation. Preserve the failing assertion.
Record the cause, patch, green replay, adjacent tests and rollback before review.
`,
      { flag: "wx", mode: 0o600 },
    );
  console.error(`Confirmed minimal reproduction. Local draft: ${path}`);
}

if (import.meta.main)
  main().catch((error) => {
    const message =
      error.message === "usage" || error.message.includes("32-bit")
        ? "Usage: pnpm test:e2e:explore <uint32> [--minimal]"
        : error.message === "environment"
          ? "Remove local environment files or use a clean checkout."
          : "Check Linux user namespaces, iproute2, Chromium and the backend environment.";
    console.error(message);
    process.exitCode = 1;
  });
