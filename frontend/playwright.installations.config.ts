import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * The suite starts its own installations, so it has no `webServer`. `globalTimeout`
 * ends before the limit of its CI step, so a slow run still writes its report.
 */
export default defineConfig({
  testDir: "./tests/e2e-real/installations",
  globalTimeout: 570_000,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    actionTimeout: 15_000,
    trace: "retain-on-failure",
    serviceWorkers: "block",
  },
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
