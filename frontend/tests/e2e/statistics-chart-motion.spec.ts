/** Statistics charts arrive once, then travel between ranges without leaving the screen. */
import { expect, test, type Page } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();

async function servePrints(page: Page) {
  let release = () => {};
  let held: Promise<void> | null = null;
  await page.route(/\/api\/v1\/analytics\/metrics\/print_outcomes\//, async (route) => {
    const params = new URL(route.request().url()).searchParams;
    const end = Date.parse(params.get("to") ?? "") - 86_400_000;
    await held;
    await route.fulfill({
      json: {
        rows: [6, 2, 0].map((ago, index) => ({
          keys: { bucket: new Date(end - ago * 86_400_000).toISOString().slice(0, 10) },
          n: index + 2,
          values: {
            completed: { value: index + 2, n: index + 2 },
            failed: { value: 0, n: 0 },
            cancelled: { value: 0, n: 0 },
          },
        })),
        labels: { printers: {}, models: {}, collections: {} },
      },
    });
  });
  return {
    hold() {
      held = new Promise((resolve) => {
        release = resolve;
      });
    },
    release: () => release(),
  };
}

const outcomes = (page: Page) => page.getByRole("application", { name: "Print outcomes" });

async function chooseRange(page: Page, name: string) {
  await page.getByRole("button", { name: /^Time range:/ }).click();
  await page
    .getByRole("dialog", { name: "Time range" })
    .getByRole("button", { name, exact: true })
    .click();
}

const ENTRANCE = "chart entrance";

async function countEntrances(page: Page) {
  let count = 0;
  page.on("console", (message) => {
    if (message.text() === ENTRANCE) count += 1;
  });
  await page.addInitScript((entrance) => {
    document.addEventListener("animationstart", ({ animationName }) => {
      if (animationName.startsWith("chart-")) console.debug(entrance);
    });
  }, ENTRANCE);
  return () => count;
}

test.describe("Statistics chart motion", () => {
  test.use({ timezoneId: "UTC" });

  test("keeps the chart on screen while another range loads", async ({ page }) => {
    const prints = await servePrints(page);
    await page.goto("/statistics?tab=series&range=30d");
    await expect(outcomes(page)).toBeVisible();
    const before = await outcomes(page).textContent();

    prints.hold();
    await chooseRange(page, "Last 7 days");
    await expect(page.locator('[aria-busy="true"]').filter({ has: outcomes(page) })).toBeVisible();
    expect(await outcomes(page).textContent()).toBe(before);

    prints.release();
    await expect.poll(() => outcomes(page).textContent()).not.toBe(before);
  });

  test("plays an entrance only when the chart first appears", async ({ page }) => {
    const entrances = await countEntrances(page);
    await servePrints(page);
    await page.goto("/statistics?tab=series&range=30d");
    await expect(outcomes(page)).toBeVisible();
    await expect.poll(entrances).toBeGreaterThan(0);
    const arrived = entrances();
    const before = await outcomes(page).textContent();

    await chooseRange(page, "Last 7 days");
    await expect.poll(() => outcomes(page).textContent()).not.toBe(before);
    expect(entrances()).toBe(arrived);
  });

  test("appears without movement under reduced motion", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const entrances = await countEntrances(page);
    await servePrints(page);
    await page.goto("/statistics?tab=series&range=30d");
    await expect(outcomes(page)).toBeVisible();
    expect(entrances()).toBe(0);
  });
});
