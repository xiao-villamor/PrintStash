import { backendShutdown, realInstallation } from "./scripts/playwright-installation";
import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

const port = Number(process.env.PLAYWRIGHT_REAL_PORT ?? 3310);
const apiPort = Number(process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410);
const api = `http://127.0.0.1:${apiPort}`;

const installation = realInstallation(apiPort, port, [
  Number(process.env.PLAYWRIGHT_NL_CHAT_PORT ?? apiPort + 1000),
]);

export default defineConfig({
  testDir: "./tests/e2e-real/ai-search",
  testMatch: process.env.PLAYWRIGHT_AI_SEARCH_SPARSE_STUDY ? "**/sparse.preplaced.ts" : undefined,
  timeout: 120000,
  expect: { timeout: 15000 },
  workers: 1,
  retries: 0,
  use: { baseURL: `http://127.0.0.1:${port}`, trace: "retain-on-failure" },
  webServer: [
    {
      command: "exec bash tests/e2e-real/scripts/start-ai-search-backend.sh",
      gracefulShutdown: backendShutdown,
      url: `${api}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 120000,
      env: { ...installation, PLAYWRIGHT_REAL_AI_SEARCH: "1", VAULT_SETUP_MODE: "trusted_network" },
    },
    {
      command: `VITE_API_URL=${api} ./node_modules/.bin/vite --port ${port} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${port}`,
      reuseExistingServer: false,
      timeout: 120000,
    },
  ],
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
