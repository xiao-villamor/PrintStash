import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";
import { diagnose, report } from "./installation.ts";
import { FRONTEND } from "./prepared.ts";

const DIRECTORY = join(FRONTEND, "tests/e2e-real/workflows");
const SPEC = ".spec.ts";

/** What a user can be asked to do: one spec of `../workflows` each. */
export const WORKFLOWS = readdirSync(DIRECTORY)
  .filter((name) => name.endsWith(SPEC))
  .map((name) => name.slice(0, -SPEC.length));

/** Tell the workflow which installation to use and where to leave its evidence. */
export const HOME = "PRINTSTASH_WORKFLOW_HOME";
export const EVIDENCE = "PRINTSTASH_WORKFLOW_EVIDENCE";

type Request = { workflow: string; evidence: string; signal: AbortSignal };

/**
 * Do a workflow in Chromium, as its user, and keep the evidence.
 *
 * Returns the exit code: 0 when every step and the browser were healthy. An installation
 * that is not ready is refused, so that its failure is not blamed on the product.
 */
export async function act(home: string, { workflow, evidence, signal }: Request): Promise<number> {
  if (!WORKFLOWS.includes(workflow))
    throw new Error(`No workflow ${workflow ?? ""}. Choose one of: ${WORKFLOWS.join(", ")}`);
  if (!evidence) throw new Error("Name a new directory for the evidence.");
  const folder = resolve(evidence);
  if (existsSync(folder) && readdirSync(folder).length)
    throw new Error(`${folder} already holds evidence. Name a new directory.`);
  const diagnosis = await diagnose(home);
  if (`${folder}/`.startsWith(`${diagnosis.home}/`))
    throw new Error("Keep the evidence outside the installation, because clean deletes it.");
  if (diagnosis.failing.length) throw new Error(report(diagnosis));
  const config = "--config=playwright.workflows.config.ts";
  const child = spawn(
    join(FRONTEND, "node_modules/.bin/playwright"),
    [
      "test",
      config,
      `/${workflow}\\${SPEC}$`,
      `--output=${join(diagnosis.home, "tmp/act")}`,
      "--reporter=list",
    ],
    {
      cwd: FRONTEND,
      env: { ...process.env, [HOME]: diagnosis.home, [EVIDENCE]: folder },
      stdio: "inherit",
    },
  );
  signal.addEventListener("abort", () => child.kill("SIGINT"));
  const [code] = await once(child, "exit");
  console.log(`evidence: ${folder}`);
  return code ?? 1;
}
