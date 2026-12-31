/** Code that waits for its first use downloads then, and the first gesture is enough. */
import { expect, test, type Page } from "@playwright/test";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";

useMockApi();

function downloadsOf(page: Page, name: string): string[] {
  const found: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (new RegExp(`/${name}(\\.tsx|-[\\w-]{8}\\.js)$`).test(pathname)) found.push(pathname);
  });
  return found;
}

test.describe("code kept for its first use", () => {
  test("lists the keyboard commands the first time they are asked for", async ({ page }) => {
    const downloads = downloadsOf(page, "keyboard-help");
    await page.goto("/");
    await collapseNavigationSidebar(page);
    await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    expect(downloads).toEqual([]);

    await page.keyboard.press("Shift+?");

    const dialog = page.getByRole("dialog", { name: "Keyboard shortcuts" });
    await expect(dialog.getByText("Search panel")).toBeVisible();
    await expect(dialog).toBeFocused();
    expect(downloads).toHaveLength(1);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  });

  test("opens the notifications with one click while their code arrives", async ({ page }) => {
    const downloads = downloadsOf(page, "task-row");
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const bell = page.getByRole("button", { name: "Notifications", exact: true });
    await expect(bell).toBeVisible();
    expect(downloads).toEqual([]);

    await bell.click();

    await expect(page.getByRole("dialog", { name: "Notifications" })).toBeVisible();
    await expect(page.getByText("No active tasks")).toBeVisible();
    await expect(bell).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog", { name: "Notifications" })).toBeHidden();
  });
});
