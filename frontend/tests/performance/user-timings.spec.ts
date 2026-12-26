/*
 * Measure Library readiness and the first sort change in a production build.
 * The mock API serves one Model, so its return URL distinguishes a committed
 * sort change even when the visible result stays the same. Assert the behavior
 * and record the timings for comparison across builds.
 */

import { expect, test, type Page } from "@playwright/test";
import type { Server } from "node:http";

import { resetMockApiState, startMockApi } from "../e2e/mock-api";
import { collapseNavigationSidebar } from "../e2e-real/util";

const apiPort = Number(process.env.PERF_API_PORT ?? 4220);

interface BrowserMetrics {
  cumulativeLayoutShift: number;
  decodedBodyBytes: number;
  domContentLoadedMs: number;
  firstContentfulPaintMs: number | null;
  largestContentfulPaintMs: number | null;
  loadMs: number;
  requests: number;
  transferredBytes: number;
}

interface PrintStashPerformanceWindow extends Window {
  __printstashPerformance?: {
    cumulativeLayoutShift: number;
    largestContentfulPaintMs: number | null;
  };
}

let api: Server;

test.beforeAll(async () => {
  api = await startMockApi(apiPort);
});

test.afterAll(async () => {
  await new Promise<void>((resolve, reject) => {
    api.close((error) => (error ? reject(error) : resolve()));
  });
});

async function installPerformanceObservers(page: Page): Promise<void> {
  await page.addInitScript(() => {
    // SAFETY: this test owns the optional instrumentation property it adds to window.
    const perfWindow = window as PrintStashPerformanceWindow;
    perfWindow.__printstashPerformance = {
      cumulativeLayoutShift: 0,
      largestContentfulPaintMs: null,
    };

    new PerformanceObserver((list) => {
      const latest = list.getEntries().at(-1);
      if (latest && perfWindow.__printstashPerformance) {
        perfWindow.__printstashPerformance.largestContentfulPaintMs = latest.startTime;
      }
    }).observe({ type: "largest-contentful-paint", buffered: true });

    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        // SAFETY: layout-shift observer entries expose the LayoutShift fields below.
        const shift = entry as PerformanceEntry & { hadRecentInput: boolean; value: number };
        if (!shift.hadRecentInput && perfWindow.__printstashPerformance) {
          perfWindow.__printstashPerformance.cumulativeLayoutShift += shift.value;
        }
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
}

async function collectBrowserMetrics(page: Page): Promise<BrowserMetrics> {
  return page.evaluate(() => {
    // SAFETY: installPerformanceObservers initializes this optional window property.
    const perfWindow = window as PrintStashPerformanceWindow;
    // SAFETY: the navigation entry type returns PerformanceNavigationTiming entries.
    const navigation = performance.getEntriesByType("navigation")[0] as
      | PerformanceNavigationTiming
      | undefined;
    // SAFETY: the resource entry type returns PerformanceResourceTiming entries.
    const resources = performance.getEntriesByType("resource") as PerformanceResourceTiming[];
    const firstContentfulPaint = performance
      .getEntriesByType("paint")
      .find((entry) => entry.name === "first-contentful-paint");

    return {
      cumulativeLayoutShift: perfWindow.__printstashPerformance?.cumulativeLayoutShift ?? 0,
      decodedBodyBytes: resources.reduce((total, resource) => total + resource.decodedBodySize, 0),
      domContentLoadedMs: navigation?.domContentLoadedEventEnd ?? 0,
      firstContentfulPaintMs: firstContentfulPaint?.startTime ?? null,
      largestContentfulPaintMs:
        perfWindow.__printstashPerformance?.largestContentfulPaintMs ?? null,
      loadMs: navigation?.loadEventEnd ?? 0,
      requests: resources.length,
      transferredBytes: resources.reduce((total, resource) => total + resource.transferSize, 0),
    };
  });
}

test.beforeEach(async ({ page }) => {
  resetMockApiState();
  await installPerformanceObservers(page);
  await page.addInitScript(() => {
    localStorage.setItem("printstash.token", "test-token");
    localStorage.setItem("printstash.startup-page.1", "/");
    localStorage.setItem("printstash.collections-pane.1", "closed");
    localStorage.setItem(
      "printstash.user",
      JSON.stringify({ id: 1, username: "tester", email: null, is_superuser: true }),
    );
  });
});

test.describe("vault performance", () => {
  test("records production vault loading and interaction timings", async ({ page }, testInfo) => {
    const main = page.getByRole("main");
    const model = main.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true });
    const loadStarted = performance.now();
    await page.goto("/");
    await expect(model).toBeVisible();
    const libraryReadyMs = performance.now() - loadStarted;
    await collapseNavigationSidebar(page);

    const sorted = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return (
        url.pathname === "/api/v1/models/browse" && url.searchParams.get("sort") === "success-desc"
      );
    });
    const interactionStarted = performance.now();
    await main.getByRole("combobox", { name: "Sort models" }).selectOption("success-desc");
    expect((await sorted).ok()).toBe(true);
    await expect(model).toHaveAttribute("href", /sort%3Dsuccess-desc/);
    await expect(model).toBeVisible();
    const sortChangeMs = performance.now() - interactionStarted;

    const browser = await collectBrowserMetrics(page);
    const metrics = {
      buildMode: process.env.PERF_BUILD_MODE === "react-compiler" ? "react-compiler" : "baseline",
      libraryReadyMs,
      sortChangeMs,
      ...browser,
    };

    console.log(`PRINTSTASH_PERF ${JSON.stringify(metrics)}`);
    await testInfo.attach("performance-metrics", {
      body: Buffer.from(`${JSON.stringify(metrics, null, 2)}\n`),
      contentType: "application/json",
    });

    expect(browser.requests).toBeGreaterThan(0);
    expect(browser.cumulativeLayoutShift).toBeGreaterThanOrEqual(0);
  });
});
