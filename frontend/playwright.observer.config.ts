import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * The suite starts its own installations, so it has no `webServer`. It records no trace,
 * because a trace keeps cookies.
 */
export default defineConfig({
  testDir: "./tests/e2e-real",
  testMatch: ["observer/*.spec.ts", "explorer/*.spec.ts"],
  globalTimeout: 900_000,
  timeout: 300_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: { actionTimeout: 15_000, trace: "off", serviceWorkers: "block" },
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
