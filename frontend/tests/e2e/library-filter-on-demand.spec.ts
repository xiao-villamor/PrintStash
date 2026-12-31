/**
 * The filter picker's results are not part of the Library's first download:
 * the panel opens and takes focus without them, stays still when they arrive,
 * and says so when they cannot be loaded.
 *
 * The routes below match the results' own file, in a build and from the
 * development server. A build's service worker would fetch it out of their reach.
 */
import { expect, test, type Page } from "@playwright/test";
import { aModelFacets, aTag } from "../../src/test-support/factories";
import { useMockApi } from "./_setup";

useMockApi();
test.use({ serviceWorkers: "block" });

const RESULTS = /library-filter-results(?!-loader)/;

const filters = (page: Page) =>
  page.getByRole("button", { name: /^Filters(?: \d+)?$/ }).filter({ visible: true });
const picker = (page: Page) => page.getByRole("dialog", { name: "Filter Models", exact: true });
const panel = (page: Page) => page.locator("#library-filter-panel");
const tags = (page: Page) => picker(page).getByRole("button", { name: /^Tags/ });

async function holdResults(page: Page) {
  const gate = Promise.withResolvers<void>();
  await page.route(RESULTS, async (route) => {
    await gate.promise;
    await route.continue();
  });
  return gate.resolve;
}

async function statusCountsArrived(page: Page) {
  await expect(page.locator(".library-status-filters")).toHaveText(/\d.*\d.*\d/);
}

async function sheetArrived(page: Page) {
  await page.waitForFunction(
    () => document.querySelector("[role=dialog]")?.getAnimations().length === 0,
  );
}

async function panelLayout(page: Page) {
  return panel(page).evaluate((root) =>
    [root, ...root.querySelectorAll('[type="search"], h3, :scope > div')].map((element) => {
      const { x, y, width, height } = element.getBoundingClientRect();
      return { of: element.tagName, x, y, width, height };
    }),
  );
}

test.describe("filter results loaded on demand", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/tags", (route) =>
      route.fulfill({ json: [aTag({ id: 1, name: "Bracket", slug: "bracket", model_count: 2 })] }),
    );
    await page.route("**/api/v1/models/facets**", (route) =>
      route.fulfill({ json: aModelFacets({ material_type: [{ value: "PLA", count: 2 }] }) }),
    );
  });

  test("requests the results when the reader points to Filters", async ({ page }) => {
    let requests = 0;
    page.on("request", (request) => {
      if (RESULTS.test(request.url())) requests += 1;
    });
    await page.goto("/");
    await expect(filters(page)).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(requests).toBe(0);
    await filters(page).hover();
    await expect.poll(() => requests).toBe(1);
  });

  test("keeps a search typed before the results arrive", async ({ page }) => {
    const release = await holdResults(page);
    await page.goto("/");
    await filters(page).click();
    await expect(filters(page)).toHaveAttribute("aria-expanded", "true");
    await expect(picker(page).getByRole("searchbox")).toBeFocused();
    await page.keyboard.type("brac");
    release();
    await expect(
      picker(page).getByRole("checkbox", { name: "Bracket", exact: true }),
    ).toBeVisible();
    await expect(picker(page).getByRole("searchbox")).toBeFocused();
    await expect(picker(page).getByRole("searchbox")).toHaveValue("brac");
  });

  test("opens from the keyboard before the results arrive", async ({ page }) => {
    const release = await holdResults(page);
    await page.goto("/");
    await filters(page).focus();
    await page.keyboard.press("Enter");
    await expect(picker(page).getByRole("searchbox")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(picker(page)).toBeHidden();
    await expect(filters(page)).toBeFocused();
    await page.keyboard.press("Enter");
    release();
    await expect(tags(page)).toBeVisible();
    await expect(picker(page).getByRole("searchbox")).toBeFocused();
  });

  test("says that the results failed to load, then works after reloading", async ({
    page,
  }, testInfo) => {
    let failing = true;
    await page.route(RESULTS, (route) => (failing ? route.abort() : route.continue()));
    await page.goto("/?material_type=PLA");
    await filters(page).click();
    await expect(picker(page).getByRole("alert")).toContainText("could not be loaded");
    await expect(picker(page).getByRole("searchbox")).toBeFocused();
    await page.screenshot({ path: testInfo.outputPath("failed.png"), animations: "disabled" });
    failing = false;
    await picker(page).getByRole("button", { name: "Reload page", exact: true }).click();
    await expect(picker(page)).toBeHidden();
    await filters(page).click();
    await expect(picker(page).getByRole("button", { name: "Material: PLA" })).toBeVisible();
  });

  for (const { layout, locale, favorites, viewport } of [
    {
      layout: "a desktop window",
      locale: "en",
      favorites: "Favorites",
      viewport: { width: 1920, height: 1080 },
    },
    {
      layout: "a window taller than the list",
      locale: "en",
      favorites: "Favorites",
      viewport: { width: 1920, height: 2000 },
    },
    {
      layout: "a language whose labels wrap",
      locale: "de",
      favorites: "Favoriten",
      viewport: { width: 1920, height: 2000 },
    },
    {
      layout: "a phone",
      locale: "en",
      favorites: "Favorites",
      viewport: { width: 390, height: 844 },
    },
    {
      layout: "a short window",
      locale: "en",
      favorites: "Favorites",
      viewport: { width: 844, height: 390 },
    },
  ])
    test(`moves nothing when the results arrive in ${layout}`, async ({ page }, testInfo) => {
      await page.setViewportSize(viewport);
      await page.addInitScript(
        (language) => localStorage.setItem("printstash.locale", language),
        locale,
      );
      const release = await holdResults(page);
      await page.goto("/");
      await page.locator('[aria-controls="library-filter-panel"]:visible').click();
      await expect(panel(page).locator("[aria-busy]")).toBeVisible();
      await expect(panel(page).getByRole("status")).toHaveCount(0);
      await statusCountsArrived(page);
      await sheetArrived(page);
      const before = await panelLayout(page);
      await page.screenshot({ path: testInfo.outputPath("pending.png"), animations: "disabled" });
      release();
      await expect(
        panel(page).getByRole("switch", { name: favorites, exact: true }),
      ).toBeAttached();
      expect(await panelLayout(page)).toEqual(before);
      await page.screenshot({ path: testInfo.outputPath("ready.png"), animations: "disabled" });
    });

  test.describe("on a touch screen", () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

    test("leaves the keyboard closed while the results arrive", async ({ page }) => {
      const release = await holdResults(page);
      await page.goto("/");
      await filters(page).tap();
      await expect(tags(page)).toHaveCount(0);
      const focused = () => page.evaluate(() => document.activeElement?.getAttribute("role"));
      const pending = await focused();
      release();
      await expect(tags(page)).toBeVisible();
      expect(await focused()).toBe(pending);
      expect(pending).toBe("dialog");
    });
  });
});
