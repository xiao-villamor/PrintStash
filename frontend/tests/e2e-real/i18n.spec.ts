/**
 * Switching the interface language, and having it stay switched.
 *
 * A language choice is stored per user and applied before the first render, so the two
 * ways it breaks are both invisible in a unit test: strings that were never translated,
 * and a choice that does not survive a reload. This checks both in one pass.
 */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar } from "./util";

// i18n (0.11.0): switching the locale translates the app's chrome — the
// Settings section nav and the profile menu's navigation links — and persists
// across a reload. `printstash.locale` lives in localStorage, shared across
// this worker's serial specs, so this test restores English when it's done.

test.describe("localization", () => {
  test("loads the Japanese font for Settings copy", async ({ page }) => {
    await page.goto("/settings?section=imports");
    await collapseNavigationSidebar(page);
    await page.evaluate(() => localStorage.setItem("printstash.locale", "ja"));
    await page.reload();

    const heading = page.getByRole("heading", {
      name: "ブラウザー拡張機能",
      exact: true,
      level: 1,
    });
    await expect(heading).toBeVisible();
    const font = await heading.evaluate(async (element) => {
      const family = getComputedStyle(element).fontFamily;
      const faces = await document.fonts.load('600 14px "Noto Sans JP Variable"', "拡張機能");
      return { family, loaded: faces.some((face) => face.status === "loaded") };
    });
    expect(font.family).toContain("Noto Sans JP Variable");
    expect(font.loaded).toBe(true);
  });

  for (const { locale, name, appearance, language } of [
    { locale: "fr", name: "Français", appearance: "Apparence", language: "Langue" },
    { locale: "ja", name: "日本語", appearance: "外観", language: "言語" },
  ]) {
    test(`keeps Settings in ${name} across a reload`, async ({ page }) => {
      await page.goto("/settings?section=design");
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: "Language: English", exact: true }).click();
      const picker = page.getByRole("menu", { name: "Language", exact: true });
      await expect(picker.getByRole("menuitemradio")).toHaveCount(6);
      await picker.getByRole("menuitemradio", { name, exact: true }).click();

      const heading = page.getByRole("heading", { name: appearance, exact: true, level: 1 });
      await expect(heading).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await expect(page.locator('link[rel="manifest"]')).toHaveAttribute(
        "href",
        `/manifest.${locale}.webmanifest`,
      );

      await page.reload();
      await expect(heading).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
      await page.getByRole("button", { name: `${language}: ${name}`, exact: true }).click();
      await expect(
        page
          .getByRole("menu", { name: language, exact: true })
          .getByRole("menuitemradio", { name, exact: true }),
      ).toBeChecked();
    });
  }

  test("fits all six languages inside the workspace language submenu", async ({ page }) => {
    await page.goto("/");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "My workspace", exact: true }).click();
    await page.getByRole("menuitem", { name: "Language: English", exact: true }).click();
    const picker = page.getByRole("menu", { name: "Language", exact: true });
    await expect(picker.getByRole("menuitemradio")).toHaveCount(6);
    await expect
      .poll(() =>
        picker.evaluate((menu) => {
          const { left, top, right, bottom } = menu.getBoundingClientRect();
          return (
            left >= 0 &&
            top >= 0 &&
            right <= window.innerWidth &&
            bottom <= window.innerHeight &&
            [...menu.querySelectorAll('[role="menuitemradio"]')].every((option) => {
              const rect = option.getBoundingClientRect();
              return (
                rect.left >= left && rect.right <= right && rect.top >= top && rect.bottom <= bottom
              );
            })
          );
        }),
      )
      .toBe(true);
  });

  test("switching to Spanish translates settings navigation and survives a reload", async ({
    page,
  }) => {
    await page.goto("/settings");
    await expect(page.getByRole("button", { name: "Appearance", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();

    await page.getByRole("button", { name: "My workspace", exact: true }).click();
    await page.getByRole("menuitem", { name: "Language: English", exact: true }).click();
    await page
      .getByRole("menu", { name: "Language" })
      .getByRole("menuitemradio", { name: "Español" })
      .click();
    await expect(page.locator("html")).toHaveAttribute("lang", "es");
    await expect(page.getByRole("heading", { name: "Ajustes" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Apariencia", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Resumen" })).toBeVisible();

    // The profile menu's navigation links translate too.
    const workspace = page.getByRole("button", { name: "Mi espacio de trabajo", exact: true });
    const language = page.getByRole("menuitem", { name: "Idioma: Español", exact: true });
    const menu = page.getByRole("menu").filter({
      has: language,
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
    await language.click();
    await page
      .getByRole("menu", { name: "Idioma" })
      .getByRole("menuitemradio", { name: "English" })
      .click();
    await expect(page.getByRole("button", { name: "Appearance", exact: true })).toBeVisible();
  });
});
