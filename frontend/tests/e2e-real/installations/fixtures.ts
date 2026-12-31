import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { basename, join } from "node:path";
import type { Browser, BrowserContext, TestInfo } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../../playwright-desktop";
import {
  LAUNCH_TIMEOUT_MS,
  restart,
  start,
  type Admin,
  type Installation,
  type Options,
} from "../harness/installation";
import { finish, type Outcome } from "../harness/journey";
import { expect, test as base, type Page } from "../helpers";
import type { Archive } from "./archive";
import { createLibrary, downloadNewBackup, type Library } from "./library";

export const SOURCE_ADMIN: Admin = { username: "source-owner", password: "source-password" };
export const TARGET_ADMIN: Admin = { username: "target-owner", password: "target-password" };

/**
 * Starts installations that share `vault`, and leaves nothing behind. Each one generates
 * its own keys, as an installation does by default, so none can read the secrets of another.
 * A launch has its own deadline and does not consume the journey's, as with Playwright's
 * `webServer`.
 */
export class Site {
  readonly vault: string;
  readonly launchesMs: number[] = [];
  readonly #home: string;
  readonly #installations: string[] = [];
  readonly #contexts: BrowserContext[] = [];
  readonly #browser: Browser;
  readonly #info: TestInfo | null;

  constructor(outputDir: string, browser: Browser, info: TestInfo | null) {
    this.#browser = browser;
    this.#info = info;
    mkdirSync(outputDir, { recursive: true });
    this.#home = mkdtempSync(join(outputDir, "site-"));
    this.vault = join(this.#home, "vault");
  }

  async #launch<T>(begin: () => Promise<T>): Promise<T> {
    const info = this.#info;
    info?.setTimeout(info.timeout + LAUNCH_TIMEOUT_MS);
    const launched = performance.now();
    const result = await begin();
    const elapsed = Math.round(performance.now() - launched);
    this.launchesMs.push(elapsed);
    info?.setTimeout(info.timeout - LAUNCH_TIMEOUT_MS + elapsed);
    return result;
  }

  async signIn({ origin }: Installation, { username, password }: Admin): Promise<Page> {
    const context = await this.#browser.newContext({
      ...DESKTOP_CHROMIUM,
      baseURL: origin,
      serviceWorkers: "block",
    });
    this.#contexts.push(context);
    const page = await context.newPage();
    await page.goto("/login");
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page
      .getByRole("navigation", { name: "Navigation", exact: true })
      .getByRole("link", { name: "Library", exact: true })
      .click();
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
    return page;
  }

  restart({ home }: Installation): Promise<void> {
    return this.#launch(() => restart(home));
  }

  install(
    name: string,
    admin: Admin,
    { vault = this.vault, env = {}, printer = [] }: Partial<Options> & { vault?: string } = {},
  ): Promise<Installation> {
    const home = join(this.#home, name);
    this.#installations.push(home);
    return this.#launch(() => start(home, { admin, vault, printer, env }));
  }

  async close(outcome: Outcome): Promise<void> {
    await Promise.all(this.#contexts.splice(0).map((context) => context.close()));
    await Promise.all(
      this.#installations.splice(0).map((home) =>
        finish(home, {
          status: outcome.status,
          expectedStatus: outcome.expectedStatus,
          attach: (name, content) => outcome.attach(`${basename(home)} ${name}`, content),
        }),
      ),
    );
  }

  remove() {
    rmSync(this.#home, { recursive: true, force: true });
  }
}

/** One archive from an installation that no longer runs, for tests that only receive it. */
export type Moved = { library: Library; archive: Archive; vault: string };

async function createMoved(site: Site): Promise<Moved> {
  const evidence: string[] = [];
  const outcome: Outcome = {
    status: "passed",
    expectedStatus: "passed",
    attach: async (name, { body, path } = {}) => {
      const text = path ? readFileSync(path, "utf8") : String(body);
      evidence.push(`${name}:\n${text.slice(-4000)}`);
    },
  };
  try {
    const source = await site.install("source", SOURCE_ADMIN);
    const page = await site.signIn(source, SOURCE_ADMIN);
    const library = await createLibrary(page, "moved-model");
    const archive = await downloadNewBackup(page);
    await site.close(outcome);
    return { library, archive, vault: site.vault };
  } catch (cause) {
    await site.close({ ...outcome, status: "failed" });
    throw new Error(["Could not prepare the moved archive", ...evidence].join("\n"), { cause });
  }
}

export const test = base.extend<{ site: Site }, { moved: Moved }>({
  site: async ({ browser }, provide, info) => {
    const site = new Site(info.project.outputDir, browser, info);
    try {
      await provide(site);
    } finally {
      const description = site.launchesMs.join("; ");
      info.annotations.push({ type: "installation launches (ms)", description });
      try {
        await site.close(info);
      } finally {
        site.remove();
      }
    }
  },
  moved: [
    async ({ browser }, provide, { project }) => {
      const site = new Site(project.outputDir, browser, null);
      try {
        await provide(await createMoved(site));
      } finally {
        site.remove();
      }
    },
    { scope: "worker", timeout: LAUNCH_TIMEOUT_MS + 120_000 },
  ],
});

export { expect };
