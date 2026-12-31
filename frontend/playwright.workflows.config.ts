import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * `pnpm harness act` runs one of these on an installation that is already running.
 * Without it each one starts its own, so there is no `webServer`. No trace is recorded,
 * because a trace keeps cookies.
 */
export default defineConfig({
  testDir: "./tests/e2e-real/workflows",
  globalTimeout: 900_000,
  timeout: 180_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: { actionTimeout: 15_000, trace: "off", serviceWorkers: "block" },
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
