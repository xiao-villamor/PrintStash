/** Reference keyboard commands retain text editing, modal ownership and safe Library returns. */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();
test.describe("Keyboard shortcuts dialog", () => {
  test.beforeEach(async ({ page }) => {
    await page.goto("/");
    const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(toggle).toBeVisible();
    if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#collections-pane")).toHaveCSS("width", "0px");
    await page.evaluate(() => {
      document.addEventListener("transitionrun", (event) => {
        const panel = event.target;
        if (
          !(panel instanceof HTMLElement) ||
          panel.role !== "dialog" ||
          event.propertyName !== "opacity"
        )
          return;
        for (const animation of panel.parentElement!.getAnimations({ subtree: true })) {
          animation.pause();
          animation.currentTime = Number(animation.effect!.getComputedTiming().duration) / 4;
        }
      });
    });
  });

  test("opens keyboard shortcuts with a gradual fade and scale", async ({ page }) => {
    const dialog = page.getByRole("dialog", { name: "Keyboard shortcuts" });

    await page.getByRole("button", { name: "Keyboard shortcuts", exact: true }).click();

    await expect
      .poll(() => dialog.evaluate((el) => el.getAnimations().some((a) => a.playState === "paused")))
      .toBe(true);
    const frame = await dialog.evaluate((el) => ({
      scale: Number.parseFloat(getComputedStyle(el).scale),
      opacity: Number(getComputedStyle(el).opacity),
      backdrop: Number(getComputedStyle(el.previousElementSibling!).opacity),
    }));
    expect(frame.opacity).toBeGreaterThan(0);
    expect(frame.opacity).toBeLessThan(0.75);
    expect(frame.backdrop).toBeCloseTo(frame.opacity);
    expect(frame.scale).toBeGreaterThan(0.98);
    expect(frame.scale).toBeLessThan(1);
  });

  test("keeps keyboard shortcuts at full size with reduced motion", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const dialog = page.getByRole("dialog", { name: "Keyboard shortcuts" });

    await page.keyboard.press("Shift+?");

    await expect
      .poll(() => dialog.evaluate((el) => el.getAnimations().some((a) => a.playState === "paused")))
      .toBe(true);
    await expect(dialog).toHaveCSS("scale", "none");
    await expect(dialog).toBeFocused();
  });
});

test.describe("Shared keyboard commands", () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
  });

  test("shows the authoritative two-column catalogue", async ({ page }) => {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Shift+?");
    const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
    for (const label of ["Find and move around", "Models", "Print results"])
      await expect(help.getByRole("heading", { name: label, exact: true })).toBeVisible();
    for (const label of [
      "Search panel",
      "Collections panel",
      "Show or hide the sidebar",
      "Show or hide details",
      "Move in the collection tree",
      "Focus Library results",
      "Move between Library results",
      "Close details, then clear the selection",
      "Rename this collection",
      "Undo the last change",
      "Show this list",
      "Choose a revision",
      "Log a print that came out OK",
      "Log a failed print, with a note",
      "Save the failure note",
    ])
      await expect(help.getByText(label, { exact: true })).toBeVisible();
    // The arrow keys and their WASD alternative share one action row.
    await expect(
      help
        .locator("dl > div")
        .filter({ has: page.getByText("Move in the collection tree", { exact: true }) })
        .getByRole("definition"),
    ).toHaveText("↑↓←→WASD");
    const groupPositions = await help
      .getByRole("heading", { level: 3 })
      .evaluateAll((headings) => headings.map((heading) => heading.getBoundingClientRect().x));
    expect(new Set(groupPositions).size).toBe(2);
    await page.keyboard.press("Shift+?");
    await expect(help).toBeHidden();
  });

  test("operates pane commands from focused text inputs", async ({ page }) => {
    await page.goto("/?c=maraio");
    await expect(page.getByRole("heading", { name: "maraio", exact: true })).toBeVisible();
    const search = page.getByRole("searchbox", { name: "Search library" });
    await page.keyboard.press("/");
    await expect(search).toBeFocused();
    await page.keyboard.press("Control+Shift+F");
    await expect(search).toBeFocused();
    await page.keyboard.press("Control+b");
    const toggle = page.locator("header").getByRole("button", { name: "Toggle sidebar" });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toBeFocused();
    await page.keyboard.press("Control+b");
    await page.keyboard.press("Control+Shift+E");
    const collection = page
      .getByRole("complementary", { name: "Library" })
      .getByRole("treeitem", { name: "maraio", exact: true });
    await expect(collection).toBeFocused();
    await page.keyboard.press("ArrowRight");
    await expect(collection).toHaveAttribute("aria-expanded", "true");
    await expect(
      page.getByRole("treeitem", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("ArrowDown");
    await expect(
      page.getByRole("treeitem", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(collection).toBeFocused();
    await page.keyboard.press("F2");
    await expect(page.getByRole("textbox", { name: "Collection name" })).toBeFocused();
  });

  test("navigates the collection tree after reopening the sidebar by keyboard", async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const pane = page.getByRole("complementary", { name: "Library" });
    const root = pane.getByRole("button", { name: "Library", exact: true });
    const folder = pane.getByRole("treeitem", { name: "maraio", exact: true });
    const model = pane.getByRole("treeitem", { name: "skadis_kitchen-roll_screw", exact: true });
    const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
    await expect(folder).toBeVisible();
    await page.keyboard.press("Control+b");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("Control+b");
    await expect(root).toBeFocused();

    await page.keyboard.press("ArrowDown");
    await expect(folder).toBeFocused();
    await expect(folder).toHaveCSS("box-shadow", "none");
    await expect(folder.locator("..")).toHaveCSS("outline-style", "solid");
    await expect(page.locator("html")).not.toHaveAttribute("data-pane-moving");
    await page.screenshot({ path: testInfo.outputPath("collection-keyboard-focus.png") });

    await page.keyboard.press("ArrowRight");
    await expect(folder).toHaveAttribute("aria-expanded", "true");
    await expect(model).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await expect(model).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(folder).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(folder).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("ArrowLeft");
    await expect(root).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(pane.getByRole("button", { name: "Expand", exact: true })).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await expect(folder).toBeVisible();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/c=maraio/);
  });

  test("navigates filtered collections with the keyboard", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const sidebar = page.getByRole("complementary", { name: "Library" });
    const filter = sidebar.getByPlaceholder("Filter collections");
    const collection = sidebar.getByRole("button", { name: "maraio", exact: true }).first();
    const model = sidebar.getByRole("button", { name: "skadis_kitchen-roll_screw", exact: true });
    await filter.fill("a");
    await expect(collection).toBeVisible();
    await expect(model).toBeVisible();

    await page.keyboard.press("ArrowDown");
    await expect(collection).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(model).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("ArrowUp");
    await expect(filter).toBeFocused();

    await page.keyboard.press("Control+Shift+E");
    await expect(collection).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/c=maraio/);
    await expect(filter).toBeFocused();
  });

  test("navigates the collection tree with compact keyboard keys", async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.goto("/");
    const sidebar = page.getByRole("complementary", { name: "Library" });
    const root = sidebar.getByRole("button", { name: "Library", exact: true });
    const folder = sidebar.getByRole("treeitem", { name: "maraio", exact: true });
    const model = sidebar.getByRole("treeitem", { name: "skadis_kitchen-roll_screw", exact: true });
    await expect(folder).toBeVisible();
    await page.keyboard.press("Control+Shift+E");
    await expect(root).toBeFocused();

    await page.keyboard.press("s");
    await expect(folder).toBeFocused();
    await expect(page.getByText("0 selected", { exact: true })).toHaveCount(0);
    await page.keyboard.press("d");
    await expect(model).toBeVisible();
    await page.keyboard.press("d");
    await expect(model).toBeFocused();
    await page.keyboard.press("w");
    await expect(folder).toBeFocused();
    await page.keyboard.press("d");
    await expect(model).toBeFocused();
    await model.dispatchEvent("keydown", { key: "ArrowUp", code: "KeyW" });
    await expect(folder).toBeFocused();
    await page.screenshot({ path: testInfo.outputPath("compact-keyboard-collections.png") });
    await page.keyboard.press("a");
    await expect(folder).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("a");
    await expect(root).toBeFocused();
  });

  test("keeps compact keyboard letters available in the collection filter", async ({ page }) => {
    await page.goto("/");
    const filter = page.getByPlaceholder("Filter collections");
    await filter.pressSequentially("wasd");

    await expect(filter).toHaveValue("wasd");
    await expect(filter).toBeFocused();
  });

  test("enters Library results from the collection tree", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    const created = await page.request.post("/api/v1/collections", {
      data: { name: "Capture bracket" },
    });
    expect(created.status()).toBe(201);
    await page.goto("/?sort=name-asc");
    const main = page.getByRole("main");
    const folders = main.getByRole("button", { name: /^(Capture bracket|maraio)/ });
    const first = folders.nth(0);
    const second = folders.nth(1);
    await expect(second).toBeVisible();
    const destination =
      (await first.getAttribute("title")) === "maraio" ? "maraio" : "capture-bracket";
    await page.keyboard.press("Control+Shift+E");
    await expect(
      page.getByRole("tree", { name: "Library" }).getByRole("button", { name: "Library" }),
    ).toBeFocused();
    await page.keyboard.press("g");
    await expect(first).toBeFocused();
    await page.keyboard.press("ArrowRight");
    await expect(second).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(first).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL((url) => url.searchParams.get("c") === destination);
  });

  test("preserves reserved keyboard ownership", async ({ page }) => {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: "Library", level: 1, exact: true }),
    ).toBeVisible();
    const input = page.getByPlaceholder("Filter collections");
    await input.focus();
    await input.evaluate((node) =>
      node.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "F",
          code: "KeyF",
          ctrlKey: true,
          shiftKey: true,
          isComposing: true,
          bubbles: true,
          cancelable: true,
        }),
      ),
    );
    await expect(page.getByRole("complementary", { name: "Search panel" })).toHaveCount(0);
    await input.blur();
    await page.keyboard.press("Shift+?");
    const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
    await expect(help).toBeVisible();
    await page.keyboard.press("Control+Shift+F");
    await expect(help).toBeFocused();
    await expect(page.getByRole("complementary", { name: "Search panel" })).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.keyboard.press("Control+Shift+F");
    await expect(page.getByRole("searchbox", { name: "Search library" })).toBeFocused();
  });

  test("consumes the captured Undo once outside text editing", async ({ page }) => {
    let restores = 0;
    const deletions: string[] = [];
    await page.route("**/api/v1/models/batch/delete", (route) => {
      deletions.push(route.request().postData() ?? "");
      return route.fulfill({
        json: { succeeded_count: 1, failed_count: 0, succeeded_ids: [1], failed: [] },
      });
    });
    await page.route("**/api/v1/models/1/restore", async (route) => {
      restores += 1;
      const model = await page.request.get("/api/v1/models/1");
      await route.fulfill({ json: await model.json() });
    });
    await page.goto("/?c=maraio");
    await expect(page.getByRole("heading", { name: "maraio", exact: true })).toBeVisible();
    await page.keyboard.press("s");
    await page
      .getByRole("checkbox", { name: "Select skadis_kitchen-roll_screw", exact: true })
      .check();
    await page.getByRole("button", { name: "Delete", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
    await expect(page.getByRole("button", { name: "Undo", exact: true })).toBeVisible();
    expect(deletions.map((body) => JSON.parse(body))).toEqual([{ model_ids: [1] }]);
    const input = page.getByPlaceholder("Filter collections");
    await input.focus();
    await page.keyboard.press("Control+z");
    expect(restores).toBe(0);
    await input.blur();
    await page.keyboard.press("Control+z");
    await expect.poll(() => restores).toBe(1);
    await page.keyboard.press("Control+z");
    await expect(page.getByText("Models restored", { exact: true })).toBeVisible();
    expect(restores).toBe(1);
  });

  test("Escape preserves the safe detail return location", async ({ page }) => {
    await page.goto("/models/1?return=%2F%3Fc%3Dmaraio%26sort%3Dname-asc");
    await expect(
      page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect.poll(() => new URL(page.url()).pathname).toBe("/");
    expect(new URL(page.url()).searchParams.get("c")).toBe("maraio");
    expect(new URL(page.url()).searchParams.get("sort")).toBe("name-asc");
  });

  test("F2 edits the Model title from its detail page", async ({ page }) => {
    await page.goto("/models/1");
    await expect(
      page.getByRole("heading", { name: "skadis_kitchen-roll_screw", exact: true }),
    ).toBeVisible();
    await page.keyboard.press("F2");
    await expect(page.getByRole("textbox", { name: "Model name" })).toBeFocused();
    await expect(page).toHaveURL(/\/models\/1$/);
  });
});
