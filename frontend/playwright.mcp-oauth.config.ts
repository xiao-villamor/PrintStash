import { backendShutdown, realInstallation } from "./scripts/playwright-installation";
import { defineConfig } from "@playwright/test";
import { MCP_ADMIN, MCP_CALLBACK_PORT } from "./tests/e2e-real/mcp-oauth/harness";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

// MCP OAuth sign-in against a production replica: the real backend with remote
// MCP enabled, the production build behind the shipped nginx configuration
// (tests/e2e-real/scripts/start-mcp-oauth-frontend.sh), and a TLS proxy in front
// because the MCP resource must be HTTPS. Requires Docker.
const port = Number(process.env.PLAYWRIGHT_MCP_PORT ?? 3450);
const innerPort = Number(process.env.PLAYWRIGHT_MCP_INNER_PORT ?? 3451);
const apiPort = Number(process.env.PLAYWRIGHT_MCP_API_PORT ?? 8450);
const origin = `https://127.0.0.1:${port}`;

const installation = realInstallation(apiPort, port, [innerPort, MCP_CALLBACK_PORT]);

export default defineConfig({
  testDir: "./tests/e2e-real/mcp-oauth",
  outputDir: "test-results/mcp-oauth",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: process.env.CI
    ? [["github"], ["html", { open: "never", outputFolder: "playwright-report/mcp-oauth" }]]
    : "list",
  use: {
    baseURL: origin,
    // Only the harness's own self-signed certificate is untrusted. Chromium
    // still enforces CSP, CORS and service worker scope. The launch flag is
    // what lets it register a service worker on that origin at all.
    ignoreHTTPSErrors: true,
    launchOptions: { args: ["--ignore-certificate-errors"] },
    trace: "retain-on-failure",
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
        VAULT_MCP_PUBLIC_URL: `${origin}/mcp`,
        VAULT_SETUP_MODE: "environment",
        VAULT_SETUP_ADMIN_USERNAME: MCP_ADMIN.username,
        VAULT_SETUP_ADMIN_PASSWORD: MCP_ADMIN.password,
      },
    },
    {
      command: "bash tests/e2e-real/scripts/start-mcp-oauth-frontend.sh",
      // SIGTERM lets the script remove its nginx container; SIGKILL would leak it.
      gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
      url: origin,
      ignoreHTTPSErrors: true,
      reuseExistingServer: false,
      timeout: 240_000,
      env: {
        PLAYWRIGHT_MCP_STATE_DIR: `${installation.PLAYWRIGHT_REAL_DATA_DIR}/mcp-oauth`,
        PLAYWRIGHT_MCP_PORT: String(port),
        PLAYWRIGHT_MCP_INNER_PORT: String(innerPort),
        PLAYWRIGHT_MCP_API_PORT: String(apiPort),
      },
    },
  ],
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
