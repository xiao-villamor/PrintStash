/**
 * Pending Imports is the browser-side review queue for URL and extension captures.
 * These flows pin navigation, responsive review, lifecycle cleanup, and source restoration.
 */
import { expect, test } from "@playwright/test";

import { captureFixtureForReview, collectPageProblems, useMockApi } from "./_setup";

useMockApi();

test.describe("pending imports", () => {
  test("keeps the Spanish queue heading on one line", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/");
    await page
      .getByRole("navigation", { name: "Navegación" })
      .getByRole("link", { name: "Pendientes", exact: true })
      .click();
    const sidebar = page.getByRole("complementary", { name: "Importaciones pendientes" });
    await expect(sidebar.getByText("No hay importaciones en la cola")).toBeVisible();
    const heading = sidebar.getByRole("heading", { name: "Importaciones pendientes" });
    expect(
      await heading.evaluate(
        (el) =>
          el.scrollHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight)) &&
          el.scrollWidth <= el.clientWidth,
      ),
    ).toBe(true);
    const open = sidebar.getByRole("link", { name: "Abrir importaciones pendientes" });
    await open.focus();
    await open.press("Enter");
    await expect(page).toHaveURL((url) => url.pathname === "/inbox");
  });

  test("desktop Pending sidebar links to the full inbox", async ({ page }) => {
    for (const route of ["/", "/inbox/41"]) {
      await page.goto(route);
      const pending = page
        .getByRole("navigation", { name: "Navigation" })
        .getByRole("link", { name: "Pending", exact: true });
      await pending.click();
      await expect(pending).toHaveAttribute("aria-expanded", "true");
      const sidebar = page.getByRole("complementary", { name: "Pending Imports" });
      await expect(sidebar.getByText("No imports in the queue")).toBeVisible();
      await expect(page).toHaveURL((url) => url.pathname === route);

      await sidebar.getByRole("link", { name: "Open inbox" }).click();
      await expect(page).toHaveURL((url) => url.pathname === "/inbox");
      const main = page.getByRole("main");
      await expect(main.getByRole("heading", { name: "Pending Imports" })).toBeVisible();
      await expect(main.getByRole("button", { name: "Add URL" })).toBeVisible();
      await expect(main.getByRole("tab", { name: /Completed/ })).toBeVisible();
    }
  });

  test("mobile navigation stays active on Pending Import detail routes", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");

    const pending = page.getByRole("link", { name: "Pending" });
    await expect(pending).toHaveAttribute("href", "/inbox");
    await pending.click();
    await expect(page).toHaveURL(/\/inbox$/);
    await expect(page.getByRole("heading", { name: "Pending Imports" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Pending" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await page.goto("/inbox/41");
    await expect(page.getByRole("link", { name: "Pending" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  test("distinguishes captured filenames on a small phone", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await captureFixtureForReview(page);
    const files = page.getByRole("group", { name: "Files to import" });
    for (const filename of ["capture-bracket.stl", "capture-bracket.3mf"]) {
      const file = files.getByText(filename, { exact: true });
      await file.scrollIntoViewIfNeeded();
      await expect(file).toBeInViewport({ ratio: 1 });
      expect(await file.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    }
    await files.getByRole("checkbox").first().click();
    await expect(files.getByRole("checkbox").first()).not.toBeChecked();
    await expect(files.getByRole("checkbox").last()).toBeChecked();
  });

  test("explains the accepted URL formats on phones", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto("/inbox");
    await page.getByRole("button", { name: "Add URL" }).click();
    const dialog = page.getByRole("dialog", { name: "Add URL" });
    const input = dialog.getByRole("textbox", { name: "Source URL" });
    await input.fill("https://example.test/bracket.stl");
    await expect(input).toHaveAccessibleDescription(
      /Model page, collection, or direct .stl\/.zip link/,
    );
    await expect(dialog.getByRole("button", { name: "Capture for review" })).toBeInViewport({
      ratio: 1,
    });
  });

  test("pending imports render as a responsive review queue", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await page.setViewportSize({ width: 390, height: 844 });
    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();
    await expect(page).toHaveURL(/\/inbox\/41$/);
    await page.getByRole("link", { name: "Back to Pending Imports", exact: true }).click();

    const queue = page.getByRole("list", { name: "Captures" });
    await expect(queue.getByRole("heading", { name: "Capture bracket" })).toBeVisible();
    await expect(queue.getByText("Printables")).toBeVisible();
    await expect(queue.getByText("Files: 2")).toBeVisible();
    await expect(queue.getByRole("link", { name: "Review" })).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
    ).toBe(true);
    expect(problems).toEqual([]);
  });

  test("clears both pending-import queue states", async ({ page }) => {
    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();
    await page.goto("/inbox");

    await page.getByRole("button", { name: "Delete import" }).click();
    await page
      .getByRole("dialog", { name: "Delete pending import?" })
      .getByRole("button", { name: "Delete import" })
      .click();
    await expect(page.getByText("No imports in the queue")).toBeVisible();

    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();
    await page.getByRole("button", { name: "Import", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Results" })).toBeVisible();
    await page.goto("/inbox");

    await page.getByRole("tab", { name: /Completed/ }).click();
    await page.getByRole("button", { name: "Clear completed" }).click();
    await page
      .getByRole("dialog", { name: "Clear completed imports?" })
      .getByRole("button", { name: "Clear completed" })
      .click();
    await expect(page.getByText("No completed imports")).toBeVisible();
  });

  test("completes the URL capture review lifecycle with partial results", async ({ page }) => {
    const problems = await collectPageProblems(page);
    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();

    await expect(page).toHaveURL(/\/inbox\/41$/);
    await expect(page.getByRole("heading", { name: "Capture bracket" })).toBeVisible();
    const files = page.getByRole("group", { name: "Files to import" });
    await expect(files.getByRole("checkbox", { name: "Select capture-bracket.stl" })).toBeChecked();
    await files.getByRole("checkbox", { name: "Select capture-bracket.3mf" }).press("Space");
    await expect(page.getByRole("button", { name: "Import", exact: true })).toBeEnabled();
    await page.getByRole("button", { name: "Import", exact: true }).click();
    const results = page.getByRole("heading", { name: "Results", exact: true }).locator("..");
    await expect(results.getByText("capture-bracket.3mf", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry failed files" })).toBeVisible();
    expect(problems, "before opening the imported model").toEqual([]);

    await results.getByRole("link", { name: "Open model", exact: true }).click();
    expect(problems, "before opening the Source tab").toEqual([]);
    await expect(
      page.getByTestId("model-detail-sidebar").getByText("Fixture maker", { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByTestId("model-detail-sidebar").getByText("CC BY 4.0", { exact: true }),
    ).toBeVisible();
    await page.getByRole("link", { name: "Source details", exact: true }).click();
    await expect(
      page
        .getByRole("region", { name: "Captured fields", exact: true })
        .getByText(
          "New balloon-powered speedboat with an inflation adapter and twin nozzles for straight, long-lasting fun.",
          { exact: true },
        ),
    ).toBeVisible();
    expect(problems, "after opening the Source tab").toEqual([]);
    const editSource = page.getByRole("button", { name: "Edit source", exact: true });
    const creator = page.getByRole("textbox", { name: "Creator", exact: true });
    const saveSource = page.getByRole("button", { name: "Save source", exact: true });
    await editSource.click();
    await creator.fill("Corrected maker");
    await saveSource.click();
    await expect(page.getByRole("link", { name: /^Printables · Corrected maker/ })).toBeVisible();
    await expect(
      page
        .getByTestId("model-detail-sidebar")
        .getByText("Captured: Fixture maker", { exact: true }),
    ).toBeVisible();
    await editSource.click();
    await page.getByRole("button", { name: "Restore captured value", exact: true }).click();
    await expect(creator).toHaveValue("Fixture maker");
    await saveSource.click();
    await expect(
      page
        .getByRole("region", { name: "Captured fields", exact: true })
        .getByText("Fixture maker", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText("Captured: Fixture maker", { exact: true })).toHaveCount(0);
    await expect(
      page.getByRole("heading", { name: "Source information", exact: true }),
    ).toBeVisible();

    expect(problems).toEqual([]);
  });

  test("pending import defaults its collection to the captured title", async ({ page }) => {
    const problems = await collectPageProblems(page);

    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();

    await page.getByRole("button", { name: "Edit destination", exact: true }).click();
    await expect(page.getByRole("combobox", { name: "Collection", exact: true })).toHaveValue(
      "new",
    );
    await expect(page.getByRole("textbox", { name: "Collection name" })).toHaveValue(
      "Capture bracket",
    );
    await page.getByRole("button", { name: "Import", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Results" })).toBeVisible();
    expect(problems).toEqual([]);
  });

  test("pending import can be deleted with its staged capture", async ({ page }) => {
    await captureFixtureForReview(page);
    // Move off the notification so its hover pause cannot cover the next action.
    await page.mouse.move(0, 0);
    await expect(
      page.getByText("Captured URL. Review it before importing.", { exact: true }),
    ).toBeHidden();
    await expect(page).toHaveURL(/\/inbox\/41$/);

    await page.getByRole("button", { name: "Delete import" }).click();
    const dialog = page.getByRole("dialog", { name: "Delete pending import?" });
    await expect(dialog).toContainText("deletes its staged files");
    await dialog.getByRole("button", { name: "Delete import" }).click();

    await expect(page).toHaveURL(/\/inbox$/);
    await expect(page.getByText("No imports in the queue", { exact: true })).toBeVisible();
  });
});
