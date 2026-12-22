import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { request, type Browser, type BrowserContext, type TestInfo } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "../../playwright-desktop";
import { createFirstAdmin, expect, test as base, type Page } from "../helpers";
import type { Archive } from "./archive";
import { Installation, LAUNCH_TIMEOUT_MS } from "./installation";
import { createLibrary, downloadNewBackup, type Library } from "./library";

export type Admin = { username: string; password: string };
export const SOURCE_ADMIN: Admin = { username: "source-owner", password: "source-password" };
export const TARGET_ADMIN: Admin = { username: "target-owner", password: "target-password" };

/**
 * Starts installations that share `vault`, and leaves nothing behind. A launch has its
 * own deadline and does not consume the journey's, as with Playwright's `webServer`.
 */
export class Site {
  readonly home: string;
  readonly vault: string;
  readonly #installations = new Map<string, Installation>();
  readonly #contexts: BrowserContext[] = [];
  readonly #browser: Browser;
  readonly #info: TestInfo | null;

  constructor(outputDir: string, browser: Browser, info: TestInfo | null) {
    this.#browser = browser;
    this.#info = info;
    mkdirSync(outputDir, { recursive: true });
    this.home = mkdtempSync(join(outputDir, "site-"));
    this.vault = join(this.home, "vault");
  }

  async #launch<T>(start: () => Promise<T>): Promise<T> {
    const info = this.#info;
    if (!info) return start();
    info.setTimeout(info.timeout + LAUNCH_TIMEOUT_MS);
    const launched = performance.now();
    const result = await start();
    info.setTimeout(info.timeout - LAUNCH_TIMEOUT_MS + (performance.now() - launched));
    return result;
  }

  async signIn(installation: Installation, { username, password }: Admin): Promise<Page> {
    const context = await this.#browser.newContext({
      ...DESKTOP_CHROMIUM,
      baseURL: installation.origin,
      serviceWorkers: "block",
    });
    this.#contexts.push(context);
    const page = await context.newPage();
    await page.goto("/login");
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
    return page;
  }

  restart(installation: Installation): Promise<void> {
    return this.#launch(() => installation.restart());
  }

  async install(
    name: string,
    admin: Admin,
    options: { vault?: string; env?: Record<string, string> } = {},
  ): Promise<Installation> {
    const installation = await this.#launch(() =>
      Installation.start({ home: join(this.home, name), vault: this.vault, ...options }),
    );
    this.#installations.set(name, installation);
    const ctx = await request.newContext();
    try {
      await createFirstAdmin(ctx, installation.api, admin);
    } finally {
      await ctx.dispose();
    }
    return installation;
  }

  async close(): Promise<{ timings: string; logs: { name: string; path: string }[] }> {
    await Promise.all(this.#contexts.splice(0).map((context) => context.close()));
    const installations = [...this.#installations];
    await Promise.all(installations.map(([, installation]) => installation.stop()));
    return {
      timings: installations.map(([name, { startupsMs }]) => `${name} ${startupsMs}`).join("; "),
      logs: installations.map(([name, { log }]) => ({ name, path: log })),
    };
  }

  remove() {
    rmSync(this.home, { recursive: true, force: true });
  }
}

/** One archive from an installation that no longer runs, for tests that only receive it. */
export type Moved = { library: Library; archive: Archive; vault: string };

async function createMoved(site: Site): Promise<Moved> {
  try {
    const source = await site.install("source", SOURCE_ADMIN);
    const page = await site.signIn(source, SOURCE_ADMIN);
    const library = await createLibrary(page, "moved-model");
    return { library, archive: await downloadNewBackup(page), vault: site.vault };
  } catch (cause) {
    const { logs } = await site.close();
    const endings = logs.map(
      ({ name, path }) => `${name}:\n${readFileSync(path, "utf8").slice(-4000)}`,
    );
    throw new Error(["Could not prepare the moved archive", ...endings].join("\n"), { cause });
  }
}

export const test = base.extend<{ site: Site }, { moved: Moved }>({
  site: async ({ browser }, provide, info) => {
    const site = new Site(info.project.outputDir, browser, info);
    try {
      await provide(site);
    } finally {
      const { timings, logs } = await site.close();
      info.annotations.push({ type: "installation starts (ms)", description: timings });
      if (info.status !== info.expectedStatus)
        for (const { name, path } of logs) await info.attach(`${name} log`, { path });
      site.remove();
    }
  },
  moved: [
    async ({ browser }, provide, { project }) => {
      const site = new Site(project.outputDir, browser, null);
      try {
        const moved = await createMoved(site);
        await site.close();
        await provide(moved);
      } finally {
        await site.close();
        site.remove();
      }
    },
    { scope: "worker", timeout: LAUNCH_TIMEOUT_MS + 120_000 },
  ],
});

export { expect };
