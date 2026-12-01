/**
 * Finding a model in a library that has grown too big to scroll.
 *
 * Search, filter, and the empty state — the three outcomes of looking for something. The
 * empty state is a real assertion rather than an afterthought: a search that silently
 * renders nothing looks identical to one that is still loading, and a user cannot tell
 * whether their model is missing or the page is broken.
 */
import { test, expect } from "./helpers";
import { createCollectionViaVault, ingestModelFixture, modelCard, uploadGcodeModel } from "./util";

test.describe("vault", () => {
  test("opens gallery cards after restoring a legacy list preference", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("ps-vault-view", "list"));
    const name = `e2e-vault-${Date.now()}`;
    await uploadGcodeModel(page, name);

    await page.reload();
    await expect(modelCard(page, name)).toBeVisible();

    await expect(page.getByRole("main")).toHaveAttribute("data-inspector-layout", "grid");
    await expect(page.getByRole("button", { name: "List View" })).toHaveCount(0);
  });

  test("the toolbar stays reachable on a phone-width viewport", async ({ page }) => {
    // Every vault control collapses behind one "More" menu below ~500px, and
    // that menu is the only way to reach half of them. A control that falls out
    // of it is unreachable on a phone with no error to explain it — and a long
    // collection name that overflows takes the whole page sideways with it.
    const collection = `e2e-mobile-${Date.now()}-long-title-readable`;
    await createCollectionViaVault(page, collection);
    await page.setViewportSize({ width: 482, height: 844 });
    await page.goto(`/?c=${encodeURIComponent(collection)}`);

    const heading = page.getByRole("heading", { name: collection, exact: true });
    await expect(heading).toBeVisible();
    await expect(page.getByRole("button", { name: "Filters", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
    await expect(page.getByRole("combobox", { name: "Sort models", exact: true })).toBeVisible();
    const more = page.getByRole("main").getByRole("button", { name: "More", exact: true });
    await expect(more).toBeVisible();
    if (process.env.PRINTSTASH_CAPTURE_UI) {
      await page.screenshot({ path: "/tmp/printstash-collection-482.png", fullPage: true });
    }

    await more.click();

    const menu = page.getByRole("menu").last();
    await expect(menu.getByRole("menuitem", { name: "Documents" })).toBeVisible();
    await expect(menu.getByRole("menuitem", { name: /Saved views/ })).toHaveCount(0);
    await expect(menu.getByRole("menuitemcheckbox", { name: "Select" })).toHaveCount(0);
    await expect(menu.getByRole("menuitem", { name: "Display" })).toHaveCount(0);
    await expect(menu.getByRole("menuitem", { name: "New multipart set" })).toBeVisible();
    // Neither the heading nor the document may scroll sideways: a horizontal
    // scrollbar on a phone hides the controls to the right of it.
    expect(await heading.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(
      true,
    );
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
  });

  test("the tag filter narrows the grid to tagged models", async ({ page }) => {
    const stamp = Date.now();
    const tag = `e2e-filter-${stamp}`;
    const tagged = `e2e-tagged-${stamp}`;
    const plain = `e2e-plain-${stamp}`;

    await ingestModelFixture(page, tagged, "stl", { tag });
    await ingestModelFixture(page, plain, "gcode");

    // Select a tag in the filter picker; only tagged Models remain.
    await page.goto("/");
    await page.getByRole("button", { name: "Filters", exact: true }).click();
    await page.getByRole("button", { name: "Tags", exact: true }).click();
    const tagChoice = page
      .getByRole("dialog", { name: "Filter Models", exact: true })
      .getByRole("checkbox", { name: tag, exact: true });
    await tagChoice.click();
    // Selection commits through the router before the controlled checkbox updates.
    await expect(tagChoice).toBeChecked();
    await expect(modelCard(page, tagged)).toBeVisible();
    await expect(modelCard(page, plain)).toHaveCount(0);
  });

  test("an unmatched search term yields the empty state", async ({ page }) => {
    await uploadGcodeModel(page, `e2e-model-${Date.now()}`);
    await page.goto("/");
    await page.getByRole("link", { name: "Search", exact: true }).click();
    const search = page.getByRole("searchbox", { name: "Search library", exact: true });
    await search.fill(`unmatched${Date.now()}`);
    await search.press("Enter");
    await expect(page).toHaveURL(/[?&]q=/);
    await expect(page.getByText("No models found", { exact: true })).toBeVisible();
    await expect(page.locator('a[href^="/models/"]')).toHaveCount(0);
  });
});
