import { browserReporters } from "./tests/critical-reporter";
import { realInstallation, selectPorts } from "./scripts/playwright-installation";
import { realServers } from "./scripts/real-servers";
import { defineConfig } from "@playwright/test";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

// Real end-to-end config: drives the actual FastAPI backend + a throwaway
// SQLite DB (see tests/e2e-real/scripts/start-backend.sh) through a real Vite
// dev server. Unlike playwright.config.ts (mock API), these tests exercise real
// persistence — create/delete really hits the database.
Object.assign(process.env, await selectPorts(process.env, true));
const port = Number(process.env.PLAYWRIGHT_REAL_PORT);
const apiPort = Number(process.env.PLAYWRIGHT_REAL_API_PORT);
// Standalone Moonraker + Spoolman emulator (backend/tests/fakes/mock_printer.py)
// for fleet.spec.ts — a real, live printer with no physical hardware involved.
const mockPrinterPort = Number(process.env.PLAYWRIGHT_MOCK_PRINTER_PORT);

const installation = realInstallation(apiPort, port, [mockPrinterPort]);

export default defineConfig({
  testDir: "./tests/e2e-real",
  // Storage-provider setup owns a separate throwaway backend and WebDAV
  // server; including it here would point it at this already-configured app.
  testIgnore: [
    // Opt-in read-only review of an existing deployment; never seed its data.
    "review/**/*.spec.ts",
    "farm-lab/**/*.spec.ts",
    "exploration/**/*.spec.ts",
    "ai-search/**/*.spec.ts",
    "analytics/**/*.spec.ts",
    "storage/**/*.spec.ts",
    "storage-presets/**/*.spec.ts",
    "critical/**/*.spec.ts",
    "onboarding/**/*.spec.ts",
    // Needs a backend started with VAULT_SETUP_ADMIN_*; its own config does that.
    "environment-admin/**/*.spec.ts",
    "delivery/**/*.spec.ts",
    "migration/**/*.spec.ts",
    "harness/**/*.spec.ts",
    // Needs the API with remote MCP behind the shipped nginx; its own config starts both.
    "mcp-oauth/**/*.spec.ts",
    "installations/**/*.spec.ts",
    "observer/**/*.spec.ts",
    "printing/**/*.spec.ts",
    "sessions/**/*.spec.ts",
    "workflows/**/*.spec.ts",
  ],
  // Generous: some specs upload a file and wait on real async ingestion.
  timeout: 120_000,
  expect: { timeout: 15_000 },
  // Serial: every test shares one backend DB, so isolation comes from unique
  // names + self-cleanup, not parallel workers.
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: browserReporters(),
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    actionTimeout: 15_000,
    trace: "retain-on-first-failure",
  },
  // `pnpm test:e2e:warm` keeps these servers between runs and names their ports.
  webServer:
    process.env.PLAYWRIGHT_REAL_WARM === "1" ? [] : realServers(installation, mockPrinterPort),
  projects: [{ name: "chromium", use: { ...DESKTOP_CHROMIUM } }],
});
