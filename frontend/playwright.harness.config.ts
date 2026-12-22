import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

/** The harness starts its own installations, so this suite has no `webServer`. */
export default defineConfig({
  testDir: "./tests/e2e-real/harness",
  timeout: 180_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
