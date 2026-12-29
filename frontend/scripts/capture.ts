import { mkdir, rm, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { chromium, type Locator, type Page } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../tests/playwright-desktop.ts";
import { installSampler, restFindings, TRACKED_IN_PAGE } from "./motion-audit/sampler.mjs";

const VERBS = ["click", "hover", "fill", "press", "open", "wait"] as const;
const ROLES = [
  "button",
  "checkbox",
  "combobox",
  "dialog",
  "heading",
  "link",
  "menuitem",
  "option",
  "radio",
  "row",
  "switch",
  "tab",
  "textbox",
] as const;
const QUIET_MS = 400;
const SETTLE_MS = 15_000;

export const USAGE = `Usage: pnpm capture <url> [step]... [--out <folder>] [--viewport 1920x1080]
                    [--scheme dark|light] [--sidebar closed|open]

Steps run in order, and each one leaves a screenshot:
  click:<role> <name>     hover:<role> <name>     fill:<label>=<value>
  click:<css>             hover:<css>             press:<key>
  open:<path>             wait:<text>
Roles: ${ROLES.join(", ")}.
Signs in with PRINTSTASH_USER and PRINTSTASH_PASSWORD when the page asks.`;

export class Usage extends Error {}

type Target = { role: (typeof ROLES)[number]; name: string } | { css: string };

export type Step =
  | { verb: "click" | "hover"; target: Target; text: string }
  | { verb: "fill"; label: string; value: string; text: string }
  | { verb: "press" | "open" | "wait"; argument: string; text: string };

export interface Capture {
  url: URL;
  steps: Step[];
  out: string;
  viewport: { width: number; height: number };
  scheme: "dark" | "light";
  sidebar: "open" | "closed";
}

function targetOf(argument: string): Target {
  const [word, ...rest] = argument.split(" ");
  const role = ROLES.find((known) => known === word);
  const name = rest.join(" ").trim();
  return role && name ? { role, name } : { css: argument };
}

export function readStep(text: string): Step {
  const end = text.indexOf(":");
  const verb = VERBS.find((known) => known === text.slice(0, end));
  const argument = text.slice(end + 1).trim();
  if (!verb || !argument) throw new Usage(`not a step: ${text}`);
  if (verb === "click" || verb === "hover") return { verb, target: targetOf(argument), text };
  if (verb !== "fill") return { verb, argument, text };
  const equals = argument.indexOf("=");
  if (equals < 1) throw new Usage(`fill needs <label>=<value>: ${text}`);
  const label = argument.slice(0, equals).trim();
  return { verb, label, value: argument.slice(equals + 1), text: `fill:${label}` };
}

function oneOf<Choice extends string>(flag: string, value: string, choices: readonly Choice[]) {
  const choice = choices.find((known) => known === value);
  if (!choice) throw new Usage(`--${flag} is ${choices.join(" or ")}, not ${value}`);
  return choice;
}

export function readCapture(args: string[]): Capture {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      out: { type: "string", default: "../reports/captures/latest" },
      viewport: { type: "string", default: "1920x1080" },
      scheme: { type: "string", default: "dark" },
      sidebar: { type: "string", default: "closed" },
    },
  });
  const [address, ...steps] = positionals;
  if (!address || !URL.canParse(address) || !/^https?:$/.test(new URL(address).protocol))
    throw new Usage("the first argument is the http address to open");
  const size = /^(\d+)x(\d+)$/.exec(values.viewport);
  if (!size) throw new Usage(`--viewport is <width>x<height>, not ${values.viewport}`);
  return {
    url: new URL(address),
    steps: steps.map(readStep),
    out: resolve(values.out),
    viewport: { width: Number(size[1]), height: Number(size[2]) },
    scheme: oneOf("scheme", values.scheme, ["dark", "light"]),
    sidebar: oneOf("sidebar", values.sidebar, ["closed", "open"]),
  };
}

export function shotName(index: number, step: string): string {
  const slug = step
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 50);
  return `${String(index).padStart(2, "0")}-${slug}.png`;
}

export interface Shot {
  step: string;
  file: string;
  problems: string[];
}

function listen(page: Page) {
  let problems: string[] = [];
  let busy = 0;
  let quietSince = Date.now();
  const place = (address: string) => new URL(address).pathname;
  const change = (by: number) => {
    busy += by;
    quietSince = Date.now();
  };
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(`console: ${message.text()}`);
  });
  page.on("pageerror", (error) => problems.push(`uncaught: ${error.message}`));
  page.on("request", () => change(1));
  page.on("requestfinished", () => change(-1));
  page.on("requestfailed", (request) => {
    change(-1);
    const reason = request.failure()?.errorText ?? "failed";
    if (reason !== "net::ERR_ABORTED")
      problems.push(`request: ${request.method()} ${place(request.url())} ${reason}`);
  });
  page.on("response", (response) => {
    if (response.status() >= 400)
      problems.push(
        `response: ${response.request().method()} ${place(response.url())} ${response.status()}`,
      );
  });
  return {
    take() {
      const taken = [...new Set(problems)];
      problems = [];
      return taken;
    },
    async quiet() {
      const deadline = Date.now() + SETTLE_MS;
      while (Date.now() < deadline) {
        const still = await page.evaluate(() =>
          document
            .getAnimations()
            .every(
              (one) =>
                one.playState !== "running" || one.effect?.getTiming().iterations === Infinity,
            ),
        );
        if (still && busy <= 0 && Date.now() - quietSince >= QUIET_MS) return;
        await page.waitForTimeout(50);
      }
      problems.push(`unsettled: still loading or moving after ${SETTLE_MS / 1000} s`);
    },
  };
}

async function enter(page: Page, address: string) {
  await page.goto(address);
  const username = page.getByRole("textbox", { name: "Username" });
  await username.or(page.locator("main")).first().waitFor({ timeout: 30_000 });
  if (!(await username.isVisible())) return;
  const { PRINTSTASH_USER: user, PRINTSTASH_PASSWORD: password } = process.env;
  if (!user || !password)
    throw new Usage("the page asks to sign in: set PRINTSTASH_USER and PRINTSTASH_PASSWORD");
  await username.fill(user);
  await page.getByRole("textbox", { name: "Password" }).fill(password);
  await page.getByRole("textbox", { name: "Password" }).press("Enter");
  await page.waitForURL((url) => !url.pathname.startsWith("/login"), { timeout: 30_000 });
  await page.goto(address);
}

async function placeSidebar(page: Page, sidebar: Capture["sidebar"]) {
  const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
  if (!(await toggle.isVisible())) return;
  const open = (await toggle.getAttribute("aria-expanded")) === "true";
  if (open !== (sidebar === "open")) await toggle.click();
}

function find(page: Page, target: Target): Locator {
  const matches =
    "css" in target ? page.locator(target.css) : page.getByRole(target.role, { name: target.name });
  return matches.filter({ visible: true }).first();
}

async function whyMissing(page: Page, step: Step): Promise<string | null> {
  if (!("target" in step) || !("role" in step.target)) return null;
  const { role, name } = step.target;
  if (await find(page, step.target).isVisible()) return null;
  const others: string[] = [];
  for (const other of ROLES)
    if (await find(page, { role: other, name }).isVisible()) others.push(other);
  const instead = others.length > 0 ? `; the page has: ${others.join(", ")}` : "";
  return `no visible ${role} named "${name}"${instead}`;
}

async function perform(page: Page, step: Step) {
  const timeout = 10_000;
  switch (step.verb) {
    case "click":
      return find(page, step.target).click({ timeout });
    case "hover":
      return find(page, step.target).hover({ timeout });
    case "fill":
      return page.getByLabel(step.label).first().fill(step.value, { timeout });
    case "press":
      return page.keyboard.press(step.argument);
    case "open":
      return void (await page.goto(new URL(step.argument, page.url()).href));
    case "wait":
      return page.getByText(step.argument).first().waitFor({ timeout });
  }
}

interface Trace {
  frames: Parameters<typeof restFindings>[0][];
}

async function atRest(page: Page): Promise<string[]> {
  await page.evaluate(installSampler, TRACKED_IN_PAGE);
  await page.waitForTimeout(100);
  const trace = await page.evaluate<Trace>("window.__motionAudit.stop()");
  return restFindings(trace.frames.at(-1)).map(({ kind, detail }) => `${kind}: ${detail}`);
}

/** Opens the page, performs the steps and leaves one screenshot and its problems per step. */
export async function capture({ url, steps, out, viewport, scheme, sidebar }: Capture) {
  await rm(join(out, "report.json"), { force: true });
  await mkdir(out, { recursive: true });
  const browser = await chromium.launch();
  const shots: Shot[] = [];
  try {
    const context = await browser.newContext({
      ...DESKTOP_CHROMIUM,
      viewport,
      colorScheme: scheme,
    });
    const page = await context.newPage();
    const heard = listen(page);
    const shoot = async (step: string) => {
      await heard.quiet();
      const file = shotName(shots.length, step);
      await page.screenshot({ path: join(out, file) });
      shots.push({ step, file, problems: [...heard.take(), ...(await atRest(page))] });
    };
    await enter(page, url.href);
    await placeSidebar(page, sidebar);
    heard.take();
    await shoot("start");
    for (const step of steps) {
      try {
        await perform(page, step);
      } catch (error) {
        const missing = await whyMissing(page, step);
        await shoot(step.text);
        const [reason] = String(error instanceof Error ? error.message : error).split("\n");
        shots.at(-1)?.problems.push(`step failed: ${missing ?? reason}`);
        break;
      }
      await shoot(step.text);
    }
  } finally {
    await browser.close();
    await writeFile(join(out, "report.json"), `${JSON.stringify(shots, null, 2)}\n`);
  }
  return shots;
}

async function main() {
  const wanted = readCapture(process.argv.slice(2));
  const shots = await capture(wanted);
  for (const { step, file, problems } of shots) {
    console.log(`${step}: ${join(wanted.out, file)}`);
    for (const problem of problems) console.log(`  ${problem}`);
  }
  process.exitCode = shots.some(({ problems }) => problems.length > 0) ? 1 : 0;
}

if (import.meta.main)
  main().catch((error: Error) => {
    console.error(error instanceof Usage ? `${error.message}\n\n${USAGE}` : error.message);
    process.exitCode = 2;
  });
