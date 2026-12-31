import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import type { JSONReport } from "@playwright/test/reporter";
import {
  classify,
  confirmDefect,
  INCONCLUSIVE,
  isInconclusive,
  journey,
  parseSeed,
  printJourney,
  type Defect,
  type Exploration,
} from "./library-journey.ts";

const JOURNEYS = {
  library: { command: "", spec: "library.spec.ts", plan: journey },
  print: { command: "print ", spec: "print-preparation.spec.ts", plan: printJourney },
};
type JourneyName = keyof typeof JOURNEYS;

const DRAFTS = {
  reopened: {
    slug: "cancelled-dialog",
    summary: `# Library reopens a cancelled collection dialog

Open a filtered collection link, dismiss creation with Escape and reload.
The G-code filter and collection must persist without reopening the dialog.
Follow APP-MAP → Library and inspect resolveLibraryNavigation.`,
  },
  "stale-opening": {
    slug: "stale-print-opening",
    summary: `# Send to printer opens on a stale Revision

Opening the dialog must offer the current recommended Revision without a plate.`,
  },
  reselected: {
    slug: "reselected-print",
    summary: `# Send to printer replaces the Revision or plate the operator chose

A refresh must keep a live Revision, its plate and the destination.`,
  },
  substituted: {
    slug: "substituted-print",
    summary: `# Send to printer substitutes a withdrawn Revision

A withdrawn choice must stay empty and block sending until the operator chooses.`,
  },
  ordered: {
    slug: "order-after-cancel",
    summary: `# Cancelling Send to printer leaves an order

Cancelling must create no print job, upload or send request.`,
  },
  misdelivered: {
    slug: "misdelivered-print",
    summary: `# Send to printer delivers the wrong bytes, destination or count

A repeated activation must upload the chosen Revision and plate exactly once.`,
  },
} satisfies Record<Defect, { slug: string; summary: string }>;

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

async function run(name: JourneyName, seed: number, minimal: boolean): Promise<Exploration> {
  const work = mkdtempSync(join(tmpdir(), "library-explore-"));
  const file = join(work, "result.json");
  const isolated = join(work, "isolated");
  try {
    const child = spawn(
      "unshare",
      [
        "-Urnpf",
        "--mount-proc",
        "--kill-child",
        "bash",
        "-ec",
        'ip link set lo up; test "$(ip -o link | wc -l)" = 1; : > "$HOME/isolated"; exec "$@"',
        "playwright",
        process.execPath,
        fileURLToPath(import.meta.resolve("@playwright/test/cli")),
        "test",
        "-c",
        "playwright.explore.config.ts",
        `tests/e2e-real/exploration/${JOURNEYS[name].spec}`,
        "--trace=off",
        "--output",
        join(work, "results"),
      ],
      {
        cwd: frontend,
        stdio: "ignore",
        env: {
          PATH: process.env.PATH,
          LD_LIBRARY_PATH: process.env.LD_LIBRARY_PATH,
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
    let interrupted = false;
    const cancel = () => {
      interrupted = true;
      child.kill("SIGKILL");
    };
    process.once("SIGINT", cancel);
    process.once("SIGTERM", cancel);
    try {
      const [code] = await once(child, "close").catch(() => [null]);
      if (interrupted) return { outcome: "interrupted", path: [] };
      if (!existsSync(isolated)) return { outcome: "isolation-unavailable", path: [] };
      if (!existsSync(file)) return { outcome: "unclassified", path: [] };
      const report: JSONReport = JSON.parse(readFileSync(file, "utf8"));
      return classify(code, report);
    } finally {
      process.off("SIGINT", cancel);
      process.off("SIGTERM", cancel);
    }
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
}

async function main() {
  const args = process.argv.slice(2);
  const name: JourneyName = args[0] === "print" ? "print" : "library";
  if (name === "print") args.shift();
  const [value, mode, ...extra] = args;
  if (!value || extra.length || (mode !== undefined && mode !== "--minimal")) throw Error("usage");
  const seed = parseSeed(value);
  for (const file of [
    "backend/.env",
    "frontend/.env",
    "frontend/.env.local",
    "frontend/.env.development",
    "frontend/.env.development.local",
  ]) {
    if (existsSync(join(root, file))) throw Error("environment");
  }
  const sha = revision();
  const minimal = mode === "--minimal";
  const { delay, actions } = JOURNEYS[name].plan(seed, minimal);
  const label = name === "print" ? "Print preparation" : "Library";
  console.log(`${label} seed ${seed}, ${delay} ms, ${actions.join(" → ")}`);
  const { outcome } = await run(name, seed, minimal);
  if (outcome === "passed") {
    console.log(`${label} exploration PASS`);
    return;
  }
  if (isInconclusive(outcome)) {
    process.exitCode = 2;
    console.error(`${label} exploration INCONCLUSIVE (${outcome}). No proposal.`);
    console.error(INCONCLUSIVE[outcome]);
    return;
  }
  process.exitCode = 1;
  if (minimal || !sha) {
    console.error(`${label} exploration FAIL (${outcome}). No proposal.`);
    return;
  }
  const minimum = JOURNEYS[name].plan(seed, true).actions;
  const path = await confirmDefect(outcome, minimum, async () => {
    const replay = await run(name, seed, true);
    return name === "print" ? replay : { outcome: replay.outcome, path: [...minimum] };
  });
  if (!path || revision() !== sha) {
    console.error("Unconfirmed reproduction or changed checkout. No proposal.");
    return;
  }
  const dir = join(root, "reports", "library-exploration");
  mkdirSync(dir, { recursive: true });
  const { slug, summary } = DRAFTS[outcome];
  const draft = join(dir, `${slug}-${sha}.md`);
  if (!existsSync(draft))
    writeFileSync(
      draft,
      `${summary}

Base \`${sha}\`. From frontend run
\`pnpm test:e2e:explore ${JOURNEYS[name].command}${seed} --minimal\`.
Minimal path with ${delay} ms latency: ${path.join(" → ")}.
Three independent minimal runs failed at the same check.

Check existing issues and PRs before opening a branch. Preserve the failing assertion.
Record the cause, patch, green replay, adjacent tests and rollback before review.
`,
      { flag: "wx", mode: 0o600 },
    );
  console.error(`Confirmed minimal reproduction. Local draft: ${draft}`);
}

if (import.meta.main)
  main().catch((error) => {
    const message =
      error.message === "usage" || error.message.includes("32-bit")
        ? "Usage: pnpm test:e2e:explore [print] <uint32> [--minimal]"
        : error.message === "environment"
          ? "Remove local environment files or use a clean checkout."
          : INCONCLUSIVE.unclassified;
    console.error(message);
    process.exitCode = 2;
  });
