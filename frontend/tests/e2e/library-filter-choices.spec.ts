/**
 * Browsing thousands of tags in the filter picker works as it does for ten:
 * keyboard, scrolling, focus and ticked tags do not depend on what is drawn.
 */
import { expect, test, type Page } from "@playwright/test";
import { aModelFacets, aTag } from "../../src/test-support/factories";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";

useMockApi();

const TAGS = 3000;

async function openPicker(page: Page) {
  await page
    .getByRole("button", { name: /^Filters(?: \d+)?$/ })
    .filter({ visible: true })
    .click();
  return page.getByRole("dialog", { name: "Filter Models", exact: true });
}

async function openTags(page: Page) {
  const picker = await openPicker(page);
  await picker.getByRole("button", { name: /^Tags/ }).click();
  await expect(tag(page, 0)).toBeInViewport();
  return picker;
}

const tag = (page: Page, index: number) =>
  page.getByRole("checkbox", { name: `Tag ${index}`, exact: true });

test.describe("filter choices with thousands of tags", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/tags", (route) =>
      route.fulfill({
        json: Array.from({ length: TAGS }, (_, index) =>
          aTag({
            id: index + 1,
            name: `Tag ${index}`,
            slug: `tag-${index}`,
            model_count: TAGS - index,
          }),
        ),
      }),
    );
    await page.route("**/api/v1/models/facets**", (route) =>
      route.fulfill({
        json: aModelFacets({
          printer_model: Array.from({ length: 150 }, (_, index) => ({
            value: `Printer model ${index}`,
            count: 1,
          })),
        }),
      }),
    );
  });

  test("filters by a tag reached by scrolling", async ({ page }) => {
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const picker = await openTags(page);
    expect(await picker.getByRole("checkbox").count()).toBeLessThanOrEqual(60);

    await tag(page, 0).focus();
    await page.keyboard.press("End");
    await expect(tag(page, TAGS - 1)).toBeInViewport({ ratio: 1 });
    await tag(page, TAGS - 4).check();

    await expect(page).toHaveURL(/tag=tag-2996/);
    await expect(tag(page, TAGS - 4)).toBeChecked();
    await expect(tag(page, TAGS - 4)).toBeInViewport({ ratio: 1 });
    await tag(page, TAGS - 4).uncheck();
    await expect(page).not.toHaveURL(/tag=/);
  });

  test("stacks the rows without gaps or overlaps", async ({ page }) => {
    await page.goto("/");
    const picker = await openTags(page);
    await tag(page, 0).focus();
    await page.keyboard.press("PageDown");
    await page.keyboard.press("PageDown");
    await expect(tag(page, 0)).not.toBeInViewport();

    const steps = await picker.getByRole("list").evaluate((list) => {
      const rows = [...list.children].map((row) => row.getBoundingClientRect());
      return rows.slice(2, -2).map((row, index) => Math.abs(rows[index + 3]!.top - row.bottom));
    });

    expect(steps.length).toBeGreaterThan(15);
    expect(Math.max(...steps)).toBeLessThan(0.1);
  });

  test("tabs from tag to tag past the first screen", async ({ page }) => {
    await page.goto("/");
    await openTags(page);
    await tag(page, 0).focus();

    for (let press = 0; press < 40; press++) await page.keyboard.press("Tab");

    await expect(tag(page, 40)).toBeFocused();
    await expect(tag(page, 40)).toBeInViewport({ ratio: 1 });
    await page.keyboard.press("Shift+Tab");
    await expect(tag(page, 39)).toBeFocused();
  });

  test("scrolls the list from the keyboard", async ({ page }) => {
    await page.goto("/");
    await openTags(page);
    await tag(page, 0).focus();

    await page.keyboard.press("End");
    await expect(tag(page, TAGS - 1)).toBeInViewport({ ratio: 1 });
    await page.keyboard.press("Home");
    await expect(tag(page, 0)).toBeInViewport({ ratio: 1 });
    for (let press = 0; press < 20; press++) await page.keyboard.press("ArrowDown");
    await expect(tag(page, 0)).not.toBeInViewport();
    await expect(tag(page, 0)).toBeFocused();
  });

  test("continues from the focused tag after scrolling away", async ({ page }) => {
    await page.goto("/");
    await openTags(page);
    await tag(page, 5).focus();
    await tag(page, 5).hover();
    await page.mouse.wheel(0, 20_000);
    await expect(tag(page, 5)).not.toBeInViewport();

    await page.keyboard.press("Tab");

    await expect(tag(page, 6)).toBeFocused();
    await expect(tag(page, 6)).toBeInViewport({ ratio: 1 });
  });

  test("reaches the last tag backwards from the footer", async ({ page }) => {
    await page.goto("/?favorites=true");
    const picker = await openTags(page);
    await picker.getByRole("button", { name: "Reset filters", exact: true }).focus();

    await page.keyboard.press("Shift+Tab");

    await expect(tag(page, TAGS - 1)).toBeFocused();
    await expect(tag(page, TAGS - 1)).toBeInViewport({ ratio: 1 });
  });

  test("Escape closes the picker from a tag far down the list", async ({ page }) => {
    await page.goto("/");
    const picker = await openTags(page);
    await tag(page, 0).focus();
    await page.keyboard.press("End");
    await tag(page, TAGS - 1).focus();

    await page.keyboard.press("Escape");

    await expect(picker).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Filters", exact: true })).toBeFocused();
  });

  test("shows the matches after typing from far down the list", async ({ page }) => {
    await page.goto("/?tag=tag-2718");
    const picker = await openTags(page);
    await tag(page, 0).focus();
    await page.keyboard.press("End");
    await expect(tag(page, TAGS - 1)).toBeInViewport();

    await picker.getByRole("searchbox").fill("tag 271");
    await expect(picker.getByRole("listitem")).toHaveCount(11);
    await expect(tag(page, 2718)).toBeChecked();
    await picker.getByRole("searchbox").fill("");

    await expect(picker.getByRole("listitem").first()).toHaveAttribute("aria-setsize", "3000");
    await expect(tag(page, 0)).toBeInViewport({ ratio: 1 });
  });

  test("draws the tags that follow another long category in a search", async ({ page }) => {
    await page.goto("/");
    const picker = await openPicker(page);
    await picker.getByRole("searchbox").fill("t");
    const tags = picker.getByRole("region", { name: "Tags", exact: true });

    await expect(tag(page, 0)).toBeAttached();
    await tags.getByRole("list").evaluate((list) => {
      const results = list.closest("section")!.parentElement!;
      const row = list.firstElementChild!.getBoundingClientRect();
      results.scrollTop += row.top - results.getBoundingClientRect().top + 100 * row.height;
    });

    await expect(tag(page, 100)).toBeInViewport({ ratio: 1 });
    await expect(tag(page, 110)).toBeInViewport({ ratio: 1 });
  });

  test("scrolls through every tag in a narrow window", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    const picker = await openTags(page);
    await tag(page, 0).focus();

    await page.keyboard.press("End");

    await expect(tag(page, TAGS - 1)).toBeInViewport({ ratio: 1 });
    expect(await picker.evaluate((sheet) => sheet.scrollWidth <= sheet.clientWidth)).toBe(true);
  });

  test("starts at the first tag after scrolling down to its category", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    const picker = await openPicker(page);
    const category = picker.getByRole("button", { name: "Tags", exact: true });
    await category.evaluate((row) => row.scrollIntoView({ block: "start" }));

    await category.click();

    await expect(tag(page, 0)).toBeInViewport({ ratio: 1 });
  });

  test("moves nothing while scrolling with reduced motion", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");
    const picker = await openTags(page);
    await tag(page, 0).focus();

    await page.keyboard.press("End");

    await expect(tag(page, TAGS - 1)).toBeInViewport({ ratio: 1 });
    const moving = await picker.getByRole("list").evaluate((list) =>
      list
        .getAnimations({ subtree: true })
        .map((animation) =>
          animation instanceof CSSTransition ? animation.transitionProperty : "keyframes",
        )
        .filter((property) => !property.includes("color")),
    );
    expect(moving).toEqual([]);
  });
});
