import { defineConfig } from "@playwright/test";
import base from "./playwright.real.config";

const servers = Array.isArray(base.webServer) ? base.webServer : [];

export default defineConfig({
  ...base,
  testMatch: "analytics/**/*.spec.ts",
  testIgnore: [],
  webServer: servers.map((server) =>
    server.command.includes("start-backend.sh")
      ? {
          ...server,
          env: {
            ...server.env,
            VAULT_ANALYTICS_URL: "duckdb:///analytics.duckdb",
            VAULT_ANALYTICS_TELEMETRY_ENABLED: "true",
            VAULT_ANALYTICS_TELEMETRY_INTERVAL: "5s",
          },
        }
      : server.command.includes("start-mock-printer.sh")
        ? { ...server, env: { ...server.env, PLAYWRIGHT_MOCK_PRINT_SECONDS: "30" } }
        : server,
  ),
});
