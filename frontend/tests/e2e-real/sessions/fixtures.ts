import { mkdirSync, mkdtempSync } from "node:fs";
import { join } from "node:path";
import { test as base, expect, type Page } from "@playwright/test";
import {
  clean,
  diagnose,
  LAUNCH_TIMEOUT_MS,
  report,
  start,
  type Installation,
} from "../harness/installation";
import { Administrator } from "./administrator";

type Shared = { installation: Installation; administrator: Administrator };

export const test = base.extend<{ evidence: void }, Shared>({
  installation: [
    async ({ browserName }, provide, { project }) => {
      mkdirSync(project.outputDir, { recursive: true });
      const home = mkdtempSync(join(project.outputDir, `${browserName}-`));
      try {
        await provide(await start(home));
      } finally {
        await clean(home);
      }
    },
    { scope: "worker", timeout: 2 * LAUNCH_TIMEOUT_MS },
  ],
  administrator: [
    async ({ installation }, provide) => provide(await Administrator.of(installation)),
    { scope: "worker" },
  ],
  baseURL: async ({ installation }, provide) => provide(installation.origin),
  extraHTTPHeaders: async ({ administrator }, provide) =>
    provide({ "X-Forwarded-For": administrator.address() }),
  serviceWorkers: "block",
  evidence: [
    async ({ installation }, provide, info) => {
      await provide();
      if (info.status === info.expectedStatus) return;
      const body = report(await diagnose(installation.home));
      await info.attach("installation", { body, contentType: "text/plain" });
    },
    { auto: true },
  ],
});

export { expect, type Page };
