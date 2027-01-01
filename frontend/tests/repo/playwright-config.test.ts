/** Every browser entry point renders desktop reviews at the agreed 1080p size. */
import { readdirSync } from "node:fs";
import { resolve } from "node:path";
import "@playwright/test";
import type { PlaywrightTestConfig } from "@playwright/test";
import { loadConfigFromFile } from "vite";
import { describe, expect, it } from "vitest";
import { seedEnvironment } from "../../scripts/playwright-installation";

const root = resolve(import.meta.dirname, "../..");
const configs = readdirSync(root).filter((name) => /^playwright(?:\..+)?\.config\.ts$/.test(name));

async function loadPlaywrightConfig(
  name: string,
  overrides: NodeJS.ProcessEnv = {},
): Promise<PlaywrightTestConfig> {
  const environment = process.env;
  process.env = { ...environment, ...overrides };
  try {
    // Load TypeScript as a Node config, preserving import.meta.url. Importing
    // through jsdom's module graph rewrites relative URLs as browser assets.
    const loaded = await loadConfigFromFile(
      { command: "serve", mode: "test" },
      resolve(root, name),
    );
    expect(loaded).not.toBeNull();
    // SAFETY: these local modules export Playwright defineConfig objects,
    // checked by tsc; the generic Node config loader gives them Vite's type.
    return loaded!.config as PlaywrightTestConfig;
  } finally {
    process.env = environment;
  }
}

describe("Playwright desktop defaults", () => {
  it.each(configs)("renders the 1080p desktop in %s", async (name) => {
    const config = await loadPlaywrightConfig(name);
    const projects = config.projects ?? [];
    const devices = projects.map((project) => ({ ...config.use, ...project.use }));

    expect(projects.length).toBeGreaterThan(0);
    expect(
      devices.map(({ viewport, deviceScaleFactor, isMobile }) => ({
        viewport,
        deviceScaleFactor,
        isMobile,
      })),
    ).toEqual(
      projects.map(() => ({
        viewport: { width: 1920, height: 1080 },
        deviceScaleFactor: 1,
        isMobile: false,
      })),
    );
  });
});

describe("Playwright evidence", () => {
  it.each(["real", "storage", "critical-backup"])(
    "requires execution evidence for the %s critical lane",
    async (suite) => {
      const file = `playwright.${suite}.config.ts`;
      const normal = await loadPlaywrightConfig(file, { PRINTSTASH_CRITICAL: undefined, CI: "1" });
      const critical = await loadPlaywrightConfig(file, {
        PRINTSTASH_CRITICAL: "release",
        CI: "1",
      });

      expect(normal.reporter).toEqual([
        ["github"],
        ["html", { open: "never" }],
        ["./tests/server-log-reporter.ts"],
      ]);
      expect(critical.reporter).toEqual([
        ["github"],
        ["html", { open: "never" }],
        ["./tests/server-log-reporter.ts"],
        ["./tests/critical-reporter.ts"],
      ]);
    },
  );

  it.each(["playwright.config.ts", "playwright.real.config.ts"])(
    "keeps the trace of a first attempt that failed in %s",
    async (name) => {
      const config = await loadPlaywrightConfig(name);

      expect(config.use?.trace).toBe("retain-on-first-failure");
    },
  );
});

describe("Playwright installation ownership", () => {
  it("isolates a seed from mixed-case storage overrides", () => {
    const env = seedEnvironment({
      PATH: "/bin",
      PLAYWRIGHT_REAL_DATA_DIR: "/tmp/installation",
      vault_db_url: "foreign",
      VaULT_DATA_RooT: "foreign",
      VAULT_STAGING_DIR: "foreign",
    });

    expect(env).toEqual({ PATH: "/bin", VAULT_DATA_ROOT: "/tmp/installation" });
  });

  it("refuses a seed without an installation", () => {
    expect(() => seedEnvironment({})).toThrow("PLAYWRIGHT_REAL_DATA_DIR");
  });

  it("shares the onboarding directory with the browser fixture", async () => {
    const { webServer } = await loadPlaywrightConfig("playwright.onboarding.config.ts", {
      PLAYWRIGHT_ONBOARDING_API_PORT: "08431",
      PLAYWRIGHT_REAL_DATA_DIR: "/tmp/onboarding-fixture",
    });
    if (!Array.isArray(webServer)) throw new Error("Missing servers");
    expect(webServer[0].env?.PLAYWRIGHT_REAL_DATA_DIR).toBe("/tmp/onboarding-fixture");
  });

  it("keeps MCP proxy files under the installation root", async () => {
    const { webServer } = await loadPlaywrightConfig("playwright.mcp-oauth.config.ts");

    if (!Array.isArray(webServer)) throw new Error("Missing servers");
    expect(webServer[1].env?.PLAYWRIGHT_MCP_STATE_DIR).toBe(
      `${webServer[0].env?.PLAYWRIGHT_REAL_DATA_DIR}/mcp-oauth`,
    );
  });

  it("assigns distinct ports to a fresh installation", async () => {
    const defaults = {
      PLAYWRIGHT_REAL_PORT: undefined,
      PLAYWRIGHT_REAL_API_PORT: undefined,
      PLAYWRIGHT_MOCK_PRINTER_PORT: undefined,
      PLAYWRIGHT_REAL_DATA_DIR: undefined,
    };
    const first = await loadPlaywrightConfig("playwright.real.config.ts", defaults);
    const second = await loadPlaywrightConfig("playwright.real.config.ts", defaults);
    const servers = first.webServer;
    if (!Array.isArray(servers) || !Array.isArray(second.webServer))
      throw new Error("Missing servers");
    expect(servers).toHaveLength(3);
    expect(new Set(servers.map((server) => new URL(server.url!).port)).size).toBe(3);
    expect(servers[0].env?.PLAYWRIGHT_REAL_DATA_DIR).not.toBe(
      second.webServer[0].env?.PLAYWRIGHT_REAL_DATA_DIR,
    );
    expect(servers[0].env?.PLAYWRIGHT_REAL_EXTRA_PORTS).toBe(
      servers[2].env?.PLAYWRIGHT_MOCK_PRINTER_PORT,
    );
    expect(servers[1].command).toContain(`VITE_API_URL=${new URL(servers[0].url!).origin} `);
  });

  it.each([
    "real",
    "analytics",
    "explore",
    "migration",
    "ai-search",
    "environment-admin",
    "onboarding",
    "mcp-oauth",
  ])("requires fresh servers for %s", async (suite) => {
    const config = await loadPlaywrightConfig(`playwright.${suite}.config.ts`);
    const servers = config.webServer;

    if (!Array.isArray(servers)) throw new Error("Missing servers");
    expect(servers.length).toBeGreaterThanOrEqual(2);
    expect(servers.every((server) => server.reuseExistingServer === false)).toBe(true);
    expect(servers[0].gracefulShutdown?.signal).toBe("SIGTERM");
    expect(servers[0].env?.PLAYWRIGHT_REAL_DATA_DIR).toBeTruthy();
    expect(servers[0].url).toBe(
      `http://127.0.0.1:${servers[0].env?.PLAYWRIGHT_REAL_API_PORT}/api/v1/health`,
    );
    expect(servers[1].url).toBe(config.use?.baseURL);
  });
});
