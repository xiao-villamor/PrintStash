import { defineConfig } from "@playwright/test";
import real from "./playwright.real.config";

export default defineConfig(real, {
  testDir: "./tests/e2e-real/exploration",
  testIgnore: [],
  retries: 0,
  globalTimeout: 180_000,
  reporter: "json",
  use: { trace: "off" },
});
