/**
 * The bottom navigation a phone gets instead of the sidebar.
 *
 * Mobile has a different navigation tree, not a narrower one, so its destinations have to
 * be reachable and its overflow sheet has to expose the rest. A desktop test cannot see
 * any of this, because the components are not rendered at all above the breakpoint.
 */
import type { Page } from "@playwright/test";
import { PIXEL_9 } from "../playwright-mobile";
import { test, expect } from "./helpers";

test.use({ ...PIXEL_9, viewport: { width: 390, height: 844 } });

const bottomNav = (page: Page) => page.getByRole("navigation", { name: "Navigation", exact: true });

test.describe("mobile layout", () => {
  test("opens Home from the first position in the phone dock", async ({ page }) => {
    await page.setViewportSize(PIXEL_9.viewport);
    await page.goto("/inbox");
    const first = bottomNav(page).getByRole("link").first();
    await expect(first).toHaveAccessibleName("Home");
    await first.tap();
    await expect(page).toHaveURL(/\/home$/);
    await expect(first).toHaveAttribute("aria-current", "page");
    await bottomNav(page).getByRole("link", { name: "Library" }).tap();
    await expect(page).toHaveURL((url) => url.pathname === "/");
  });

  test("opens Similar models from mobile navigation", async ({ page }) => {
    await page.goto("/");
    const nav = bottomNav(page);
    await expect(nav).toBeVisible();
    await expect(nav.getByRole("link", { name: "Library" })).toBeVisible();
    await nav.getByRole("button", { name: "More" }).tap();
    await page.getByRole("menuitem", { name: "Similar models", exact: true }).tap();
    await expect(page).toHaveURL(/\/library\/similar$/);
  });

  test("'More' sheet exposes overflow destinations and navigates", async ({ page }) => {
    await page.goto("/");
    await bottomNav(page).getByRole("button", { name: "More" }).tap();

    // The bottom sheet holds overflow destinations and account actions.
    const sheet = page.getByRole("menu");
    await expect(sheet.getByRole("menuitem", { name: "Settings" })).toBeVisible();

    await sheet.getByRole("menuitem", { name: "Settings" }).tap();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(page.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
  });
});
