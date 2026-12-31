import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * The suite starts its own installation, so it has no `webServer`. One worker shares it
 * between the journeys, which keep apart by using accounts and Models of their own.
 */
export default defineConfig({
  testDir: "./tests/e2e-real/sessions",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    actionTimeout: 15_000,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
