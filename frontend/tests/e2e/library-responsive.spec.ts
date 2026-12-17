/** Library controls fit the available pane without sacrificing titles or access to actions. */
import { expect, test } from "@playwright/test";

import { localeDefinitions } from "../../src/locales/catalogs";
import { aCollectionNode, aModelListItem } from "../../src/test-support/factories";
import { PIXEL_9 } from "../playwright-mobile";
import { useMockApi } from "./_setup";

useMockApi();

const collectionName = "aw11-mr2-cupholder-bracket";

// Layout fixtures use real endpoint shapes; layout assertions observe rendered geometry.
test.beforeEach(async ({ page }) => {
  const collection = aCollectionNode({
    id: 1,
    name: collectionName,
    path: "maraio",
    tags: [],
    has_readme: false,
  });
  await page.route("**/api/v1/collections/lookup?**", (route) =>
    route.fulfill({ json: { collection, ancestors: [] } }),
  );
  await page.route("**/api/v1/collections/children?**", (route) =>
    route.fulfill({ json: { items: [], next_cursor: null } }),
  );
  await page.route("**/api/v1/models/browse?**", (route) =>
    route.fulfill({
      json: {
        items: Array.from({ length: 8 }, (_, index) => ({
          kind: "model",
          model: aModelListItem({ id: index + 1, name: `Responsive bracket ${index + 1}` }),
        })),
        total: 8,
        next_cursor: null,
        browse_revision: "r1",
        authorization_revision: "a1",
        geometry_revision: null,
      },
    }),
  );
});

test.describe("Phone collection layout", () => {
  test.use(PIXEL_9);
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({
        json: {
          items: [
            aCollectionNode({ id: 1, name: collectionName, path: "maraio", parent_id: null }),
          ],
          next_cursor: null,
        },
      }),
    );
  });

  test("keeps Upload anchored during the first phone folder request", async ({ page }) => {
    const requested = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    await page.route("**/api/v1/collections/children?**", async (route) => {
      requested.resolve();
      await release.promise;
      await route.fallback();
    });
    await page.goto("/");
    const main = page.getByRole("main");
    const upload = main.getByRole("button", { name: "Upload", exact: true });
    try {
      await requested.promise;
      await expect(upload).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const loading = await upload.boundingBox();
      await expect(main.getByRole("button", { name: "Filters", exact: true })).toBeHidden();
      release.resolve();
      await expect(main.getByRole("button", { name: /^aw11-mr2/ })).toBeVisible();
      expect(await upload.boundingBox()).toEqual(loading);
    } finally {
      release.resolve();
    }
  });

  test("reserves the phone collection actions while models load", async ({ page }) => {
    const release = Promise.withResolvers<void>();
    await page.route("**/api/v1/models/browse?**", async (route) => {
      await release.promise;
      await route.fallback();
    });
    await page.goto("/");
    const main = page.getByRole("main");
    const filters = main.getByRole("button", { name: "Filters", exact: true });
    const upload = main.getByRole("button", { name: "Upload", exact: true });
    const positions = () => Promise.all([filters.boundingBox(), upload.boundingBox()]);
    try {
      await expect(main.locator(".library-collection-placeholder").first()).toBeVisible();
      await expect(filters).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const loading = await positions();
      release.resolve();
      await expect(main.getByRole("button", { name: /^aw11-mr2/ })).toBeVisible();
      await expect(main.getByRole("button", { name: "New collection" })).toBeVisible();
      expect(await positions()).toEqual(loading);
    } finally {
      release.resolve();
    }
  });

  test("keeps the previous phone folder steady until its replacement arrives", async ({ page }) => {
    await page.goto("/");
    const main = page.getByRole("main");
    const folder = main.getByRole("button", { name: /^aw11-mr2/ });
    await expect(folder).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const initial = await folder.boundingBox();
    const requested = Promise.withResolvers<void>();
    const release = Promise.withResolvers<void>();
    await page.route("**/api/v1/models/browse?**", async (route) => {
      requested.resolve();
      await release.promise;
      await route.fallback();
    });
    try {
      await folder.tap();
      await requested.promise;
      await expect(page).toHaveURL(/c=maraio/);
      // The press briefly scales the tile. The response is still held while
      // the tile returns to its resting size and position.
      await expect.poll(() => folder.boundingBox()).toEqual(initial);
    } finally {
      release.resolve();
    }
    await expect(main.getByRole("heading", { name: collectionName, level: 1 })).toBeVisible();
  });
});

test.describe("Touch controls in collection headers", () => {
  test.use(PIXEL_9);

  for (const locale of Object.keys(localeDefinitions)) {
    test(`keeps the collection actions on one phone row in ${locale}`, async ({ page }) => {
      await page.addInitScript((code) => localStorage.setItem("printstash.locale", code), locale);
      await page.goto("/?c=maraio");
      const header = page.locator(".library-collection-header");
      await expect(header.getByRole("heading", { name: collectionName })).toBeVisible();
      await expect(header.getByRole("button")).toHaveCount(6);
      await page.evaluate(() => document.fonts.ready);
      for (const width of [412, 320]) {
        await page.setViewportSize({ width, height: 923 });
        const buttons = await header.getByRole("button").evaluateAll((buttons) =>
          buttons.map((el) => {
            const { left, right, width, height, top } = el.getBoundingClientRect();
            return { left, right, width, height, top };
          }),
        );
        expect(buttons).toHaveLength(6);
        for (const box of buttons) {
          expect(box.width).toBeGreaterThanOrEqual(44);
          expect(box.height).toBeGreaterThanOrEqual(44);
          expect(box.left).toBeGreaterThanOrEqual(0);
          expect(box.right).toBeLessThanOrEqual(width);
        }
        const actions = buttons.slice(1);
        expect(new Set(actions.map(({ top }) => top)).size).toBe(1);
      }
    });
  }

  test("restores focus on leaving the phone metadata editors", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/?c=maraio");
    const header = page.locator(".library-collection-header");
    const tag = header.getByRole("button", { name: "Añadir etiqueta" });
    const description = header.getByRole("button", { name: "Añadir una descripción" });
    await tag.tap();
    const field = header.getByRole("textbox");
    await expect(field).toBeFocused();
    await expect(field).toHaveCSS("font-size", "16px");
    await field.press("Escape");
    await expect(tag).toBeFocused();
    await description.tap();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("textbox")).toHaveCSS("font-size", "16px");
    for (const button of await dialog.getByRole("button").all()) {
      expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    await dialog.getByRole("button", { name: "Cancelar" }).tap();
    await expect(description).toBeFocused();
  });

  test("makes the phone folder expander easy to tap in both states", async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({
        json: {
          items: ["Parts", "Tools"].map((name, index) =>
            aCollectionNode({ id: index + 2, name, path: name.toLowerCase(), parent_id: null }),
          ),
          next_cursor: null,
        },
      }),
    );
    await page.goto("/");
    const folders = page.getByRole("region", { name: "Library" });
    const more = folders.getByRole("button", { name: "1 more", exact: true });
    const fewer = folders.getByRole("button", { name: "Show fewer" });
    await expect(more).toBeVisible();
    await expect.poll(async () => (await more.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await more.tap();
    await expect(folders.getByText("Tools", { exact: true })).toBeVisible();
    await expect.poll(async () => (await fewer.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await fewer.tap();
    await expect(folders.getByText("Tools", { exact: true })).toBeHidden();
  });

  test("returns to the selected phone folder beyond the first row", async ({ page }) => {
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({
        json: {
          items: new URL(route.request().url()).searchParams.has("parent_id")
            ? []
            : [
                aCollectionNode({ id: 2, name: "Parts", path: "parts", parent_id: null }),
                aCollectionNode({ id: 1, name: collectionName, path: "maraio", parent_id: null }),
              ],
          next_cursor: null,
        },
      }),
    );
    await page.goto("/");
    const folders = page.getByRole("region", { name: "Library" });
    await folders.getByRole("button", { name: "1 more", exact: true }).tap();
    const selected = folders.getByRole("button", { name: /^aw11-mr2/ });
    await selected.tap();
    await expect(page.getByRole("heading", { name: collectionName, level: 1 })).toBeVisible();
    // Let the departing collection strip unmount, as it does while reading the child.
    await expect(page.getByText("Parts", { exact: true })).toHaveCount(0);
    await page.goBack();
    await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    await expect(selected).toBeInViewport({ ratio: 1 });
    await expect(page.getByText(/previous reading position could not be restored/)).toHaveCount(0);
    await folders.getByRole("button", { name: "Show fewer" }).tap();
    await expect(selected).toBeHidden();
  });
});

test.describe("Library responsive layout", () => {
  for (const width of [320, 824, 1440]) {
    test(
      width < 768
        ? "keeps secondary breadcrumbs out of the phone header"
        : `keeps Recent folders inside the viewport at ${width}px`,
      async ({ page }) => {
        const label = "PrintStash/Organization/Gridfinity/Workshop/" + "NestedCollection".repeat(8);
        await page.setViewportSize({ width, height: 900 });
        // Recent entries resolve their current server label when the menu opens.
        await page.route("**/api/v1/collections/lookup?**", (route) =>
          route.fulfill({
            json: {
              collection: aCollectionNode({
                id: 1,
                path: "maraio",
                name: label,
                display_path: label,
              }),
              ancestors: [],
            },
          }),
        );
        await page.addInitScript((folderLabel) => {
          localStorage.setItem(
            "ps-recent-folders-labelled",
            JSON.stringify([["maraio", folderLabel]]),
          );
        }, label);
        await page.goto("/");
        await expect(
          page.getByRole("heading", { name: "Library", level: 1, exact: true }),
        ).toBeVisible();
        if (width < 768) {
          await expect(page.getByRole("button", { name: "Recent", exact: true })).toBeHidden();
          return;
        }
        await page.getByRole("button", { name: "Recent", exact: true }).click();

        const menu = page.getByRole("menu");
        const folder = menu.getByRole("menuitem", { name: label, exact: true });
        await expect(folder).toBeVisible();
        await expect(folder).toHaveAttribute("title", label);
        const bounds = await menu.evaluate((element) => ({
          left: element.getBoundingClientRect().left,
          right: element.getBoundingClientRect().right,
          content: element.scrollWidth,
          width: element.clientWidth,
        }));
        expect(bounds.left).toBeGreaterThanOrEqual(0);
        expect(bounds.right).toBeLessThanOrEqual(width);
        expect(bounds.content).toBeLessThanOrEqual(bounds.width + 1);
        await expect(menu.getByRole("menuitem", { name: "Clear recent folders" })).toBeVisible();
      },
    );
  }

  for (const width of [320, 390, 640, 824, 1044, 1440]) {
    test(`keeps the full collection heading readable at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/?c=maraio");
      const heading = page.getByRole("heading", { level: 1, name: collectionName, exact: true });
      await expect(heading).toBeVisible();

      const bounds = await heading.evaluate((element) => ({
        content: element.scrollWidth,
        box: element.clientWidth,
      }));
      expect(bounds.content).toBeLessThanOrEqual(bounds.box + 1);
      const upload = await page.getByRole("button", { name: "Upload", exact: true }).boundingBox();
      expect(upload).not.toBeNull();
      expect(upload!.x + upload!.width).toBeLessThanOrEqual(width);
    });
  }

  for (const width of [824, 1440]) {
    for (const density of ["Comfortable", "Compact"]) {
      test(`uses the available width for a ${density} grid at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.addInitScript(
          (value) => localStorage.setItem("ps-vault-density", value),
          density.toLowerCase(),
        );
        await page.goto("/");
        await expect(page.getByRole("article")).toHaveCount(8);

        const bounds = await page
          .getByRole("article")
          .first()
          .evaluate((card) => {
            const grid = card.parentElement!;
            const first = card.getBoundingClientRect();
            const row = [...grid.children]
              .map((child) => child.getBoundingClientRect())
              .filter((box) => Math.abs(box.top - first.top) < 1);
            return {
              edge: Math.max(...row.map((box) => box.right)),
              available: grid.getBoundingClientRect().right,
            };
          });
        expect(Math.abs(bounds.available - bounds.edge)).toBeLessThanOrEqual(1);
      });
    }
  }

  test("keeps collection tag entry in the metadata band", async ({ page }) => {
    await page.setViewportSize({ width: 824, height: 1000 });
    await page.goto("/?c=maraio");
    const tags = page.getByRole("button", { name: "Add tag", exact: true });
    const description = page.getByRole("button", {
      name: "Add a description",
      exact: true,
    });
    await expect(description).toBeVisible();

    const tagsBox = await tags.boundingBox();
    const descriptionBox = await description.boundingBox();
    expect(tagsBox).not.toBeNull();
    expect(descriptionBox).not.toBeNull();
    const band = await page.locator(".library-collection-meta").boundingBox();
    expect(band).not.toBeNull();
    for (const box of [tagsBox!, descriptionBox!]) {
      expect(box.y).toBeGreaterThanOrEqual(band!.y);
      expect(box.y + box.height).toBeLessThanOrEqual(band!.y + band!.height);
    }
  });

  test("keeps description editor actions reachable on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 900 });
    await page.goto("/?c=maraio");
    await page.getByRole("button", { name: "Add a description", exact: true }).click();
    await expect(page.getByRole("textbox", { name: "Description", exact: true })).toBeVisible();

    const hint = await page
      .getByText("Markdown · paste or drop images", { exact: true })
      .boundingBox();
    expect(hint).not.toBeNull();
    expect(hint!.x + hint!.width).toBeLessThanOrEqual(320);
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Add a description", exact: true }),
    ).toBeVisible();
  });

  test("keeps collection breadcrumbs inside the pane", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 900 });
    await page.goto("/?c=maraio");
    const heading = page.getByRole("heading", { name: collectionName, exact: true });
    await expect(heading).toBeVisible();

    const bounds = await page
      .locator("header nav")
      .evaluate((nav) => ({ width: nav.scrollWidth, available: nav.clientWidth }));
    expect(bounds.width).toBeLessThanOrEqual(bounds.available + 1);
  });

  test("opens the desktop filters from a narrow tablet pane", async ({ page }) => {
    await page.setViewportSize({ width: 824, height: 900 });
    await page.goto("/");
    const trigger = page.getByRole("button", { name: "Filters", exact: true });
    await trigger.click();

    await expect(page.getByRole("dialog", { name: "Filter Models", exact: true })).toBeVisible();
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "Filter Models", exact: true })).toBeHidden();
  });

  test("opens the filter drawer on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");
    await page.getByRole("button", { name: "Filters", exact: true }).click();

    await expect(page.getByRole("dialog", { name: "Filter Models", exact: true })).toBeVisible();
  });

  test("keeps the filter controls visible at the end of the phone list", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto("/");
    const trigger = page.getByRole("button", { name: "Filters", exact: true });
    await trigger.click();
    const dialog = page.getByRole("dialog", { name: "Filter Models", exact: true });
    const close = dialog.getByRole("button", { name: "Close", exact: true });
    const last = dialog.getByRole("button", { name: "Print history", exact: true });
    for (const viewport of [
      { width: 320, height: 568 },
      { width: 568, height: 320 },
    ]) {
      await page.setViewportSize(viewport);
      await last.scrollIntoViewIfNeeded();
      await expect(last).toBeInViewport({ ratio: 1 });
      await expect(close).toBeInViewport({ ratio: 1 });
      await expect(dialog.getByRole("button", { name: "Reset filters" })).toBeInViewport({
        ratio: 1,
      });
    }
    await close.click();
    await expect(dialog).toBeHidden();
    await expect(trigger).toBeFocused();
  });

  test("keeps secondary actions available in a narrow pane", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");
    await page.getByRole("main").getByRole("button", { name: "More", exact: true }).click();

    const menu = page.getByRole("menu");
    await expect(menu.getByRole("menuitem", { name: "Library tools" })).toHaveCount(0);
    await expect(menu.getByRole("menuitem", { name: "New multipart set" })).toBeVisible();
    await expect(menu.getByRole("menuitem", { name: "Documents", exact: true })).toBeVisible();
  });

  test("opens a multipart set from the lower edge of the Library menu", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({
        json: {
          items: [aCollectionNode({ id: 2, name: "Parts", path: "parts", parent_id: null })],
          next_cursor: null,
        },
      }),
    );
    await page.goto("/");
    const main = page.getByRole("main");
    await expect(main.getByText("Parts", { exact: true })).toBeVisible();
    await main.getByRole("button", { name: "More", exact: true }).click();
    const item = page.getByRole("menuitem", { name: "New multipart set" });
    await expect(item).toBeInViewport({ ratio: 1 });
    const rect = (await item.boundingBox())!;
    await page.mouse.click(rect.x + rect.width / 2, rect.y + rect.height - 6);
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  test("fits both multipart actions on a small Spanish phone", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/");
    await page.getByRole("button", { name: "Nuevo conjunto multiparte" }).click();
    const dialog = page.getByRole("dialog");
    const cancel = dialog.getByRole("button", { name: "Cancelar" });
    const create = dialog.getByRole("button", { name: "Crear conjunto multiparte" });
    await create.scrollIntoViewIfNeeded();
    await expect(create).toBeInViewport({ ratio: 1 });
    await expect(cancel).toBeInViewport({ ratio: 1 });
    await cancel.click();
    await expect(dialog).toBeHidden();
  });

  test("displays the complete Spanish quick-filter questions on phones", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/");
    await page.getByRole("button", { name: "Filtros", exact: true }).click();
    const dialog = page.getByRole("dialog");
    for (const name of ["Impreso", "Tiene candidatos similares"]) {
      const question = dialog.getByText(name, { exact: true });
      await expect(question).toBeVisible();
      expect(await question.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(
        1,
      );
      const group = dialog.getByRole("group", { name, exact: true });
      const answer = group.getByRole("button").last();
      await answer.scrollIntoViewIfNeeded();
      await expect(answer).toBeInViewport({ ratio: 1 });
      expect((await answer.boundingBox())!.height).toBeGreaterThanOrEqual(36);
    }
  });

  for (const width of [320, 390, 824, 1440]) {
    test(`fits library actions within the toolbar at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/");
      const toolbar = page.getByRole("main").locator(".library-model-toolbar");
      await expect(toolbar.getByRole("button", { name: "Filters", exact: true })).toBeVisible();
      await expect(toolbar.getByRole("button", { name: "More", exact: true })).toBeVisible();
      await expect(
        page.getByRole("main").getByRole("button", { name: "New collection", exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole("checkbox", { name: "Select Responsive bracket 1", exact: true }),
      ).toBeVisible();
      const bounds = await toolbar.boundingBox();
      expect(bounds).not.toBeNull();
      expect(bounds!.x).toBeGreaterThanOrEqual(0);
      expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
        true,
      );
    });
  }

  test("shows the first model below a folder on short phones", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.route("**/api/v1/collections/children?**", (route) =>
      route.fulfill({
        json: {
          items: [aCollectionNode({ id: 2, name: "Parts", path: "parts", parent_id: null })],
          next_cursor: null,
        },
      }),
    );
    await page.goto("/");
    const main = page.getByRole("main");
    await expect(
      main.getByRole("region", { name: "Library" }).getByText("Parts", { exact: true }),
    ).toBeVisible();
    const first = main.getByRole("checkbox", { name: "Select Responsive bracket 1", exact: true });
    await expect(first).toBeInViewport({ ratio: 1 });
    const filters = main.getByRole("button", { name: "Filters", exact: true });
    const sort = main.getByRole("combobox", { name: "Sort models" });
    const positions = await Promise.all([filters.boundingBox(), sort.boundingBox()]);
    expect(Math.abs(positions[0]!.y - positions[1]!.y)).toBeLessThan(2);
    await main.getByRole("button", { name: "New collection", exact: true }).click();
    await expect(main.getByRole("textbox", { name: "Collection name" })).toBeInViewport({
      ratio: 1,
    });
  });

  test("aligns library actions with Filters", async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const toolbar = page.getByRole("main").locator(".library-model-toolbar");
    const filters = toolbar.getByRole("button", { name: "Filters", exact: true });
    const boxes = await Promise.all([
      filters.boundingBox(),
      toolbar.getByRole("button", { name: "More", exact: true }).boundingBox(),
      toolbar.getByRole("combobox", { name: "Sort models", exact: true }).boundingBox(),
    ]);
    expect(boxes.every((box) => box !== null)).toBe(true);
    const centers = boxes.map((box) => box!.y + box!.height / 2);
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1);
    expect(boxes[1]!.x).toBeGreaterThan(boxes[0]!.x);
    await page.screenshot({
      path: testInfo.outputPath("library-actions-toolbar.png"),
      animations: "disabled",
    });
  });

  test("follows the visible toolbar order with the keyboard on phones", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");
    const main = page.getByRole("main");
    await main.getByRole("button", { name: "Filters", exact: true }).focus();

    await page.keyboard.press("Tab");
    await expect(main.getByRole("combobox", { name: "Sort models", exact: true })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(main.getByRole("button", { name: "More", exact: true })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menuitem", { name: "Similar models", exact: true })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(main.getByRole("button", { name: "More", exact: true })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(
      main.getByRole("checkbox", { name: "Select Responsive bracket 1", exact: true }),
    ).toBeFocused();
  });

  test("selects directly from a card using the keyboard on a phone", async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");
    const checkbox = page.getByRole("checkbox", {
      name: "Select Responsive bracket 1",
      exact: true,
    });
    await expect(page.getByRole("button", { name: "Done", exact: true })).toHaveCount(0);
    await checkbox.focus();
    await page.keyboard.press("Space");
    await expect(checkbox).toBeChecked();
    await expect(page).toHaveURL((url) => url.pathname === "/");
    await expect(page.getByRole("button", { name: "Done", exact: true })).toBeVisible();
    await page.screenshot({
      path: testInfo.outputPath("direct-selection-phone.png"),
      animations: "disabled",
    });
    await checkbox.press("Space");
    await expect(checkbox).not.toBeChecked();
    await expect(page.getByRole("button", { name: "Done", exact: true })).toHaveCount(0);
  });

  test("starts collection creation from the phone toolbar", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");

    await page
      .getByRole("main")
      .getByRole("button", { name: "New collection", exact: true })
      .click();

    await expect(
      page
        .getByRole("dialog", { name: "New collection", exact: true })
        .getByRole("textbox", { name: "Name", exact: true }),
    ).toBeVisible();
  });

  test("navigates to Similar models from the phone toolbar", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/");

    await page.getByRole("main").getByRole("button", { name: "More", exact: true }).click();
    await page.getByRole("menuitem", { name: "Similar models", exact: true }).click();

    await expect(page).toHaveURL(/\/library\/similar$/);
  });

  test("reserves the same card columns while results load", async ({ page }) => {
    const pending = Promise.withResolvers<void>();
    await page.setViewportSize({ width: 824, height: 1000 });
    await page.route("**/api/v1/models/browse?**", async (route) => {
      await pending.promise;
      await route.fallback();
    });
    await page.goto("/");
    try {
      const loading = page
        .getByRole("main")
        .getByRole("status", { name: "Loading...", exact: true });
      await expect(loading).toBeVisible();
      const reserved = await loading.evaluate(
        (element) => element.querySelector(".library-model-card")!.getBoundingClientRect().width,
      );
      pending.resolve();
      await expect(page.getByRole("article")).toHaveCount(8);

      const loaded = await page.getByRole("article").first().boundingBox();
      expect(loaded).not.toBeNull();
      expect(Math.abs(loaded!.width - reserved)).toBeLessThanOrEqual(1);
    } finally {
      pending.resolve();
    }
  });

  test("keeps description editing discoverable without hover", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 900 });
    await page.route("**/api/v1/collections/lookup?**", (route) =>
      route.fulfill({
        json: {
          collection: aCollectionNode({
            id: 1,
            name: collectionName,
            path: "maraio",
            has_readme: true,
          }),
          ancestors: [],
        },
      }),
    );
    await page.route("**/api/v1/collections/1/readme", (route) =>
      route.fulfill({ json: { readme: "Parts for the cupholder." } }),
    );
    await page.goto("/?c=maraio");
    const edit = page.getByRole("button", { name: "Edit", exact: true });
    await expect(edit).toBeVisible();

    expect(await edit.evaluate((button) => getComputedStyle(button).opacity)).toBe("1");
    await edit.click();
    await expect(page.getByRole("textbox", { name: "Description", exact: true })).toHaveValue(
      "Parts for the cupholder.",
    );
  });
});

test.describe("Collection header", () => {
  test("uses the prototype collection header with inline tag persistence", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    const collection = aCollectionNode({
      id: 1,
      name: collectionName,
      path: "maraio",
      tags: ["functional"],
      has_readme: true,
    });
    await page.route("**/api/v1/collections/lookup?**", (route) =>
      route.fulfill({ json: { collection, ancestors: [] } }),
    );
    await page.route("**/api/v1/collections/1/readme", (route) =>
      route.fulfill({ json: { readme: "Base in PETG for UV resistance." } }),
    );
    await page.route("**/api/v1/collections/1/tags", async (route) => {
      expect(route.request().method()).toBe("PUT");
      collection.tags = route.request().postDataJSON().tags;
      await route.fulfill({ json: collection });
    });
    await page.goto("/?c=maraio");
    const header = page.locator(".library-collection-header");
    await expect(header.getByText("Base in PETG for UV resistance.")).toBeVisible();
    expect((await header.locator(".collection-header-tag").first().boundingBox())!.height).toBe(24);
    await header.getByRole("button", { name: "Add tag", exact: true }).click();
    await header.getByRole("textbox", { name: "New tag" }).fill("outdoor");
    await header.getByRole("textbox", { name: "New tag" }).press("Enter");
    await expect(header.getByRole("button", { name: "Remove tag outdoor" })).toBeVisible();
    await page.reload();
    await header.getByRole("button", { name: "Remove tag functional" }).click();
    await expect(header.getByRole("button", { name: "Remove tag functional" })).toHaveCount(0);
    expect(collection.tags).toEqual(["outdoor"]);
    await expect(header.getByRole("button", { name: "Remove tag outdoor" })).toBeVisible();
  });

  test("keeps the prototype desktop Models toolbar in one row", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const toolbar = page.locator(".library-model-toolbar");
    const filters = toolbar.getByRole("button", { name: /^Filters(?: \d+)?$/ });
    const status = toolbar.getByRole("radiogroup", { name: "Filter models by status" });
    await expect(filters).toBeVisible();
    await expect(filters.locator("svg")).toHaveCount(1);
    await expect(status.getByRole("radio", { name: /^Needs test/ })).toBeEnabled();
    await expect(toolbar.getByRole("button", { name: "More", exact: true })).toBeVisible();
    const boxes = await Promise.all(
      [
        toolbar.getByRole("heading", { name: "Models" }),
        status,
        filters,
        toolbar.getByRole("combobox", { name: "Sort models" }),
      ].map((locator) => locator.boundingBox()),
    );
    const centers = boxes.map((box) => box!.y + box!.height / 2);
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1);
    await status.getByRole("radio", { name: /^Ready/ }).click();
    await expect(page).toHaveURL(/revision_status=known_good/);
    await filters.focus();
    await page.keyboard.press("Shift+F10");
    await expect(page.getByRole("menuitem", { name: "Documents", exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(filters).toBeFocused();
  });

  test("persists the inline collection title", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const collection = aCollectionNode({
      id: 1,
      name: "Planter with legs",
      path: "maraio",
      has_readme: true,
    });
    let description =
      "Base in PETG for UV resistance. Legs are fine in PLA. Use a brim on the large pieces.";
    let renames = 0;
    await page.route("**/api/v1/collections/lookup?**", (route) =>
      route.fulfill({ json: { collection, ancestors: [] } }),
    );
    await page.route("**/api/v1/collections/1", async (route) => {
      if (route.request().method() !== "PATCH") return route.fallback();
      renames++;
      collection.name = route.request().postDataJSON().name;
      await route.fulfill({ json: collection });
    });
    await page.route("**/api/v1/collections/1/readme", async (route) => {
      if (route.request().method() === "PUT") description = route.request().postDataJSON().readme;
      await route.fulfill({ json: { readme: description } });
    });
    await page.goto("/?c=maraio");
    const heading = page.getByRole("heading", { name: "Planter with legs", exact: true });
    await expect(heading).toBeVisible();
    const headingBounds = await heading.boundingBox();
    await page.getByRole("button", { name: "Rename Planter with legs" }).click();
    const name = page.getByRole("textbox", { name: "Collection name" });
    await expect(name).toBeFocused();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    const inputBounds = await name.boundingBox();
    expect(inputBounds!.height).toBe(40);
    expect(Math.abs(inputBounds!.y - headingBounds!.y)).toBeLessThan(6);
    await expect(name).toHaveCSS("font-size", "20px");
    await name.fill("Discard this");
    await name.press("Escape");
    await expect(page.getByRole("button", { name: "Rename Planter with legs" })).toBeFocused();
    expect(renames).toBe(0);
    await page.keyboard.press("F2");
    await expect(name).toHaveValue("Planter with legs");
    await name.fill("Outdoor planter");
    await name.press("Enter");
    await expect(page.getByRole("heading", { name: "Outdoor planter", exact: true })).toBeVisible();
    expect(renames).toBe(1);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Outdoor planter", exact: true })).toBeVisible();
  });

  test("persists a compact collection description", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const collection = aCollectionNode({
      id: 1,
      name: collectionName,
      path: "maraio",
      has_readme: true,
    });
    let description =
      "Base in PETG for UV resistance. Legs are fine in PLA. Use a brim on the large pieces.";
    await page.route("**/api/v1/collections/lookup?**", (route) =>
      route.fulfill({ json: { collection, ancestors: [] } }),
    );
    await page.route("**/api/v1/collections/1/readme", async (route) => {
      if (route.request().method() === "PUT") description = route.request().postDataJSON().readme;
      await route.fulfill({ json: { readme: description } });
    });
    await page.goto("/?c=maraio");
    await page.getByText(description, { exact: true }).hover();
    await page.getByRole("button", { name: "Edit", exact: true }).click();
    const editor = page.getByRole("textbox", { name: "Description", exact: true });
    await expect(editor).toBeFocused();
    await expect(editor).toHaveAttribute("rows", "3");
    await expect(editor).toHaveCSS("font-size", "13px");
    await editor.fill("Use a brim on the large pieces.");
    await editor.press("Control+Enter");
    await expect(editor).toBeHidden();
    await expect(page.getByText("Use a brim on the large pieces.", { exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByText("Use a brim on the large pieces.", { exact: true })).toBeVisible();
  });
});
