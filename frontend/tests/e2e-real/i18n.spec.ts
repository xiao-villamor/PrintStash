/**
 * Switching the interface language, and having it stay switched.
 *
 * A language choice is stored per user and applied before the first render, so the two
 * ways it breaks are both invisible in a unit test: strings that were never translated,
 * and a choice that does not survive a reload. This checks both in one pass.
 */
import { test, expect } from "./helpers";

// i18n (0.11.0): switching the locale translates the app's chrome — the
// Settings section nav and the profile menu's navigation links — and persists
// across a reload. `printstash.locale` lives in localStorage, shared across
// this worker's serial specs, so this test restores English when it's done.

test.describe("localization", () => {
  test("switching to Spanish translates settings navigation and survives a reload", async ({
    page,
  }) => {
    await page.goto("/settings");
    await expect(page.getByRole("button", { name: "Appearance", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();

    await page.getByRole("button", { name: "My workspace", exact: true }).click();
    await page.getByRole("menuitemradio", { name: "Español" }).click();
    await expect(page.locator("html")).toHaveAttribute("lang", "es");
    await expect(page.getByRole("heading", { name: "Ajustes" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Apariencia", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Resumen" })).toBeVisible();

    // The profile menu's navigation links translate too.
    const workspace = page.getByRole("button", { name: "Mi espacio de trabajo", exact: true });
    const menu = page.getByRole("menu").filter({
      has: page.getByRole("menuitemradio", { name: "Español", exact: true }),
    });
    if (!(await menu.isVisible())) await workspace.click();
    await expect(
      page
        .getByRole("navigation", { name: "Navegación" })
        .getByRole("link", { name: "Impresoras" }),
    ).toBeVisible();
    await expect(menu.getByRole("menuitem", { name: "Ajustes" })).toBeVisible();
    await page.keyboard.press("Escape");

    await page.reload();
    await expect(page.getByRole("button", { name: "Apariencia", exact: true })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "es");

    // Restore English so specs that assert on English copy later in this worker
    // aren't affected.
    await workspace.click();
    await page.getByRole("menuitemradio", { name: "English" }).click();
    await expect(page.getByRole("button", { name: "Appearance", exact: true })).toBeVisible();
  });
});
