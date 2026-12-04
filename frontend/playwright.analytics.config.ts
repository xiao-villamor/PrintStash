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
          },
        }
      : server,
  ),
});
