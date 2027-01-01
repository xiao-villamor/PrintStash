import type { PlaywrightTestConfig } from "@playwright/test";
import { backendShutdown, type realInstallation } from "./playwright-installation.ts";

type Server = Extract<PlaywrightTestConfig["webServer"], readonly unknown[]>[number];

/** The servers of the general real suite: the API, Vite and an emulated printer. */
export function realServers(
  installation: ReturnType<typeof realInstallation>,
  mockPrinterPort: number,
): (Server & { url: string })[] {
  const port = installation.PLAYWRIGHT_REAL_PORT;
  const apiBase = `http://127.0.0.1:${installation.PLAYWRIGHT_REAL_API_PORT}`;
  return [
    {
      command: "exec bash tests/e2e-real/scripts/start-backend.sh",
      gracefulShutdown: backendShutdown,
      stdout: process.env.CI ? "pipe" : "ignore",
      url: `${apiBase}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 240_000,
      env: { ...installation, VAULT_SETUP_MODE: "trusted_network" },
    },
    {
      command: `VITE_API_URL=${apiBase} ./node_modules/.bin/vite --port ${port} --strictPort --host 127.0.0.1`,
      url: `http://127.0.0.1:${port}`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "bash tests/e2e-real/scripts/start-mock-printer.sh",
      url: `http://127.0.0.1:${mockPrinterPort}/printer/info`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { PLAYWRIGHT_MOCK_PRINTER_PORT: String(mockPrinterPort) },
    },
  ];
}
