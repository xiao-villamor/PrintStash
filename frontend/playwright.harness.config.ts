import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/**
 * The harness starts its own installations, so this suite has no `webServer`.
 * `act` drives the product, so it runs with the journeys that every product change runs.
 * `globalTimeout` ends before the limit of its CI step, so a slow run still writes its
 * report. The worker then cleans the installation of the test it was running.
 * A test tagged `@alone` changes the checkout every installation runs from, so it waits
 * for the others.
 */
export default defineConfig({
  testDir: "./tests/e2e-real/harness",
  testIgnore: "act.spec.ts",
  globalTimeout: 450_000,
  timeout: 180_000,
  expect: { timeout: 15_000 },
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: process.env.CI ? 3 : 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  projects: [
    { name: "chromium", grepInvert: /@alone/, use: { ...DESKTOP_CHROMIUM } },
    {
      name: "alone",
      grep: /@alone/,
      dependencies: ["chromium"],
      use: { ...DESKTOP_CHROMIUM },
    },
  ],
});
