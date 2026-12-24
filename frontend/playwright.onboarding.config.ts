import { backendShutdown, realInstallation } from "./scripts/playwright-installation";
import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";
const port = Number(process.env.PLAYWRIGHT_ONBOARDING_PORT ?? 3331);
const apiPort = Number(process.env.PLAYWRIGHT_ONBOARDING_API_PORT ?? 8431);
const apiBase = `http://127.0.0.1:${apiPort}`;
const installation = realInstallation(apiPort, port);

export default defineConfig({
  testDir: "./tests/e2e-real/onboarding",
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  use: { baseURL: `http://127.0.0.1:${port}`, trace: "retain-on-failure" },
  webServer: [
    {
      command: "exec bash tests/e2e-real/scripts/start-backend.sh",
      gracefulShutdown: backendShutdown,
      url: `${apiBase}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        ...installation,
        VAULT_SETUP_MODE: "trusted_network",
      },
    },
    {
      command: `VITE_API_URL=${apiBase} ./node_modules/.bin/vite --port ${port} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${port}`,
      reuseExistingServer: false,
    },
  ],
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
