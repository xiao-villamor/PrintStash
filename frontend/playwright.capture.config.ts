import { defineConfig } from "@playwright/test";
import base from "./playwright.config";
import { DESKTOP_CHROMIUM } from "./tests/playwright-desktop";

export default defineConfig({
  ...base,
  outputDir: "test-results/capture",
  retries: 0,
  projects: [
    {
      name: "capture",
      use: {
        ...DESKTOP_CHROMIUM,
        launchOptions: { slowMo: 350 },
        screenshot: "on",
        video: { mode: "on", size: { width: 1920, height: 1080 } },
      },
    },
  ],
});
