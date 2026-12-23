import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * The journeys of the printing and sessions suites that every product change runs, by their
 * `@pr-smoke` tag, and the test of `pnpm harness act`, which does a workflow as its user. They start their own installations, so there is no `webServer`. The
 * complete suites keep their own configuration, and each project has the limit of its suite.
 */
export default defineConfig({
  testDir: "./tests/e2e-real",
  grep: /@pr-smoke/,
  globalTimeout: 330_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: { ...DESKTOP_CHROMIUM, actionTimeout: 15_000, trace: "retain-on-failure" },
  projects: [
    { name: "act", testMatch: "harness/act.spec.ts", timeout: 180_000 },
    { name: "sessions", testMatch: "sessions/*.spec.ts", timeout: 60_000 },
    {
      name: "printing",
      testMatch: "printing/*.spec.ts",
      timeout: 180_000,
      use: { serviceWorkers: "block" },
    },
  ],
});
