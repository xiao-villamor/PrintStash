import { backendShutdown, realInstallation } from "./scripts/playwright-installation";
import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

const port = Number(process.env.PLAYWRIGHT_MIGRATION_PORT ?? 3324);
const apiPort = Number(process.env.PLAYWRIGHT_MIGRATION_API_PORT ?? 8424);
const installation = realInstallation(apiPort, port);

export default defineConfig({
  testDir: "./tests/e2e-real/migration",
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: "retain-on-failure",
    // Catch timezone-less UTC deadlines that appear expired outside UTC.
    timezoneId: "Europe/Madrid",
  },
  webServer: [
    {
      command: "exec bash tests/e2e-real/scripts/start-backend.sh",
      gracefulShutdown: backendShutdown,
      url: `http://127.0.0.1:${apiPort}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 240_000,
      env: {
        ...installation,
        VAULT_SETUP_MODE: "trusted_network",
      },
    },
    {
      command: `VITE_API_URL=http://127.0.0.1:${apiPort} ./node_modules/.bin/vite --port ${port} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${port}`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
