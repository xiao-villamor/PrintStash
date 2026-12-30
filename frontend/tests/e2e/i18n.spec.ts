/** Locale selection reaches React, persisted settings and the offline shell. */
import { test, expect } from "@playwright/test";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";
useMockApi();

declare global {
  interface Window {
    __initialLocaleHeadings: string[];
  }
}

test.describe("localization", () => {
  for (const { locale, expected, forbidden } of [
    { locale: "en", expected: "Settings", forbidden: "Ajustes" },
    { locale: "es", expected: "Ajustes", forbidden: "Settings" },
  ]) {
    test(`uses the saved locale from the first heading: ${locale}`, async ({ page }) => {
      await page.addInitScript(
        ({ locale }) => {
          localStorage.setItem("printstash.locale", locale);
          const headings: string[] = [];
          Object.defineProperty(window, "__initialLocaleHeadings", { value: headings });
          new MutationObserver(() => {
            document.querySelectorAll("h1").forEach((heading) => {
              headings.push(heading.textContent ?? "");
            });
          }).observe(document, { subtree: true, childList: true, characterData: true });
        },
        { locale },
      );
      await page.goto("/settings");
      await expect(
        page.getByRole("heading", { name: expected, exact: true, level: 1 }),
      ).toBeVisible();
      const headings = await page.evaluate(() => window.__initialLocaleHeadings);
      expect(headings).toContain(expected);
      expect(headings).not.toContain(forbidden);
      await expect(page.locator("html")).toHaveAttribute("lang", locale);
    });
  }

  test("switches languages from a native name search", async ({ page }) => {
    await page.goto("/settings");
    await collapseNavigationSidebar(page);
    const search = page.getByRole("searchbox", { name: "Search settings" });
    await search.fill("espanol");
    await page.getByRole("button", { name: "Appearance Español" }).click();
    await page.getByRole("button", { name: "Language: English" }).click();
    await page.getByRole("menuitemradio", { name: "Español" }).click();
    await expect(page.getByRole("heading", { name: "Apariencia", level: 1 })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("button", { name: "Idioma: Español" })).toBeVisible();
    await page.getByRole("searchbox", { name: "Buscar ajustes" }).fill("日本語");
    await expect(page.getByRole("button", { name: "Apariencia 日本語" })).toBeVisible();
  });

  for (const width of [1280, 390]) {
    test(`language selection survives reload at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await page.goto("/settings?section=design");
      await page.getByRole("button", { name: "Language: English", exact: true }).click();
      await page
        .getByRole("menu", { name: "Language" })
        .getByRole("menuitemradio", { name: "Español", exact: true })
        .click();
      await expect(
        page.getByRole("heading", { name: "Apariencia", exact: true, level: 1 }),
      ).toBeVisible();
      await expect(page.locator("html")).toHaveAttribute("lang", "es");
      await page.reload();
      await expect(
        page.getByRole("heading", { name: "Apariencia", exact: true, level: 1 }),
      ).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Idioma: Español", exact: true }),
      ).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      ).toBe(true);
    });
  }

  test("search shortcut works with localized accessible labels", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("button", { name: "My workspace", exact: true }).click();
    await page.getByRole("menuitem", { name: "Language: English", exact: true }).click();
    await page
      .getByRole("menu", { name: "Language" })
      .getByRole("menuitemradio", { name: "Español" })
      .click();
    await page.keyboard.press("Escape");
    await page.keyboard.press("/");
    await expect(
      page.getByRole("searchbox", { name: "Buscar en la biblioteca", exact: true }),
    ).toBeFocused();
  });

  test("renames the collection tree after switching languages", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("tree", { name: "Library" })).toBeAttached();
    await page.getByRole("button", { name: "My workspace", exact: true }).click();
    await page.getByRole("menuitem", { name: "Language: English", exact: true }).click();
    await page.getByRole("menuitemradio", { name: "Español" }).click();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("tree", { name: "Biblioteca" })).toBeAttached();
  });

  test("names the existing printer file in Spanish", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/models/1?tab=revisions");
    await page.getByRole("button", { name: "Preparar impresión", exact: true }).first().click();
    await expect(page.getByRole("dialog")).toContainText(
      "Ya se ha subido a ender como skadis_kitchen-roll_screw_PLA_30m12s.gcode.",
    );
  });

  test("labels the successful print total in Spanish", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/models/1?tab=revisions");
    const ender = page
      .getByRole("list", { name: "Resultados por impresora" })
      .getByRole("listitem")
      .filter({ hasText: "ender" });
    await expect(ender.getByText("2 bien", { exact: true })).toBeVisible();
  });

  test("keeps all three default measurements visible in German", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "de"));
    await page.goto("/");
    const facts = page.locator(".library-card-facts").filter({ hasText: "0,20 mm" }).first();
    await expect(facts).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    expect(await facts.evaluate((row) => row.scrollWidth <= row.clientWidth)).toBe(true);
  });

  test("localizes the offline shell without an API or network", async ({ page, context }) => {
    await page.goto("/offline.html");
    await page.evaluate(async () => {
      localStorage.setItem("printstash.locale", "es");
      await navigator.serviceWorker.register("/sw.js");
      await navigator.serviceWorker.ready;
    });
    await page.reload();
    await expect(page.getByRole("heading", { name: "PrintStash está sin conexión" })).toBeVisible();
    // A first offline navigation has no cached application document to render.
    await page.evaluate(async () => {
      for (const name of await caches.keys()) await (await caches.open(name)).delete("/");
    });
    await context.setOffline(true);
    await page.goto("/not-cached-yet");
    await expect(page.getByRole("heading", { name: "PrintStash está sin conexión" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Volver a intentar" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "es");
    await expect(page).toHaveTitle("PrintStash · Sin conexión");
  });
});
