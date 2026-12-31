import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test as base, type BrowserContext, type Page } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../../playwright-desktop";
import { EVIDENCE, HOME } from "../harness/act";
import { locate, observe, start, type Admin, type Installation } from "../harness/installation";
import { finish } from "../harness/journey";
import { watchBrowser } from "../observer/browser";
import { compareProblems } from "../observer/judge";
import { redact } from "../observer/redact";
import { collapseNavigationSidebar } from "../util";

const QUIET_MS = 5_000;
const settled = (page: Page) =>
  page.waitForLoadState("networkidle", { timeout: QUIET_MS }).catch(() => undefined);
const NOTHING = { address: "", facts: [], absent: [], alerts: [], deep: false };

type Visit = { user: string; page: Page; watch: Awaited<ReturnType<typeof watchBrowser>> };
type Step = { title: string; user: string; screenshot: string; seconds: number; passed: boolean };

/**
 * The people who use an installation, and the evidence of what they did.
 *
 * Each `step` ends with a screenshot, also when it fails. `fact` keeps what the workflow
 * read from the public API. When the workflow ends, `save` adds what went wrong in every
 * browser, and what the API and the printer emulator then report. It returns the problems
 * that no user was told about.
 *
 * `run` differs in each run, so a repeated workflow never meets the names of the last one.
 * `expectProblem` names a failed request that says nothing about the product, and the
 * evidence keeps both.
 */
export class Workflow {
  readonly installation: Installation;
  readonly admin: Admin;
  readonly run = Date.now().toString(36);
  readonly #folder: string;
  readonly #open: () => Promise<BrowserContext>;
  readonly #visits: Visit[] = [];
  readonly #steps: Step[] = [];
  readonly #facts: { name: string; json: string }[] = [];
  readonly #expected: { problem: RegExp; because: string }[] = [];
  readonly #secrets: string[] = [];

  constructor(installation: Installation, folder: string, open: () => Promise<BrowserContext>) {
    if (!installation.admin) throw new Error("A workflow needs a configured installation.");
    this.installation = installation;
    this.admin = installation.admin;
    this.#folder = folder;
    this.#open = open;
    mkdirSync(folder, { recursive: true });
  }

  async signIn({ username, password }: Admin): Promise<Page> {
    this.#secrets.push(password);
    const context = await this.#open();
    const watch = await watchBrowser(context, this.#secrets);
    const page = await context.newPage();
    this.#visits.push({ user: username, page, watch });
    await this.step(page, `${username} signs in`, async () => {
      await page.goto("/login");
      await this.enter(page, { username, password });
      await collapseNavigationSidebar(page);
    });
    return page;
  }

  async enter(page: Page, { username, password }: Admin): Promise<void> {
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("link", { name: "Library", exact: true })
      .click();
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
  }

  async step(page: Page, title: string, act: () => Promise<void>): Promise<void> {
    const user = this.#visits.find((visit) => visit.page === page)?.user ?? "unknown";
    const number = String(this.#steps.length + 1).padStart(2, "0");
    const screenshot = `${number}-${title.toLowerCase().replaceAll(/[^a-z0-9]+/g, "-")}.png`;
    const step = { title, user, screenshot, seconds: 0, passed: false };
    const begun = performance.now();
    this.#steps.push(step);
    try {
      await base.step(title, act);
      step.passed = true;
    } finally {
      step.seconds = Math.round((performance.now() - begun) / 1000);
      await settled(page);
      await page.screenshot({ path: join(this.#folder, screenshot), animations: "disabled" });
    }
  }

  async read(page: Page, path: string) {
    const response = await page.request.get(`/api/v1/${path}`);
    expect(response.status(), path).toBe(200);
    return response.json();
  }

  fact<T>(name: string, value: T): void {
    this.#facts.push({ name, json: JSON.stringify(value) });
  }

  expectProblem(problem: RegExp, because: string): void {
    this.#expected.push({ problem, because });
  }

  async save() {
    await Promise.all(this.#visits.map(({ page }) => settled(page)));
    const browser = this.#visits.map(({ user, watch }) => {
      const { problems, notices } = watch.evidence();
      const unhandled = compareProblems(problems, notices, NOTHING, {
        gone: new Map(),
        troubled: false,
      }).filter(({ subject }) => !this.#expected.some(({ problem }) => problem.test(subject)));
      return { user, unhandled, problems, notices };
    });
    const { home, api, origin } = this.installation;
    const now = await observe(home, { admin: this.admin }).catch((error: Error) => ({
      unobserved: error.message,
    }));
    const expected = this.#expected.map(({ problem, because }) => `${problem.source}: ${because}`);
    const evidence = {
      api,
      origin,
      steps: this.#steps,
      browser,
      expected,
      facts: Object.fromEntries(this.#facts.map(({ name, json }) => [name, JSON.parse(json)])),
      ...now,
    };
    const text = redact(JSON.stringify(evidence, null, 2), this.#secrets);
    writeFileSync(join(this.#folder, "evidence.json"), text);
    if ("unobserved" in now) throw new Error(`The installation did not answer: ${now.unobserved}`);
    return browser.flatMap(({ user, unhandled }) => unhandled.map((one) => ({ user, ...one })));
  }
}

/**
 * Uses the installation of `pnpm harness act`, or starts one of its own.
 *
 * A problem in a browser fails the workflow even when every step passed, because its user
 * would have seen something break without being told.
 */
export const test = base.extend<{ workflow: Workflow }>({
  workflow: async ({ browser }, provide, info) => {
    const running = process.env[HOME];
    const own = info.outputPath("installation");
    const contexts: BrowserContext[] = [];
    try {
      const installation = running ? locate(running) : await start(own);
      const folder = process.env[EVIDENCE] ?? info.outputPath("evidence");
      const workflow = new Workflow(installation, folder, async () => {
        const context = await browser.newContext({
          ...DESKTOP_CHROMIUM,
          baseURL: installation.origin,
          serviceWorkers: "block",
        });
        contexts.push(context);
        return context;
      });
      await provide(workflow);
      expect(await workflow.save(), "problems in the browser that its user was not told").toEqual(
        [],
      );
    } finally {
      await Promise.all(contexts.map((context) => context.close()));
      if (!running) await finish(own, info);
    }
  },
});

export { expect };
