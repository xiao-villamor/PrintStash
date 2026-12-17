/** Narrow settings panels retain the current section and expose every control after rotation. */
import { expect, test } from "@playwright/test";
import { searchConfiguration } from "../../src/test-support/search";
import { useMockApi } from "./_setup";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";

useMockApi();

test.use({ viewport: { width: 320, height: 568 } });

test.describe("Pixel 9", () => {
  test.use(PIXEL_9);

  test("keeps Trash inside the settings frame after rotating a phone", async ({ page }) => {
    await page.goto("/settings?section=trash");
    const items = page.getByRole("region", { name: "Deleted items" });
    await expect(items).toBeVisible();
    for (const viewport of [PIXEL_9.viewport, PIXEL_9_LANDSCAPE]) {
      await page.setViewportSize(viewport);
      const frame = page.locator(".settings-frame");
      await expect.poll(() => frame.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
      const bounds = (await frame.boundingBox())!;
      const card = (await items.boundingBox())!;
      expect(card.x + card.width).toBeLessThanOrEqual(bounds.x + bounds.width);
    }
  });

  test("keeps the end of Appearance in view after rotating the phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/settings?section=design");
    const last = page.getByRole("checkbox", { name: "Información del laminador" });
    await last.evaluate((el) => el.scrollIntoView({ block: "center" }));
    await expect(last).toBeInViewport({ ratio: 1 });
    await page.setViewportSize(PIXEL_9_LANDSCAPE);
    await expect(last).toBeInViewport({ ratio: 1 });
    await page.setViewportSize(PIXEL_9.viewport);
    await expect(last).toBeInViewport({ ratio: 1 });
    await page.getByRole("tab", { name: "Usuarios y acceso" }).tap();
    await expect(page.getByRole("button", { name: "Crear usuario", exact: true })).toBeInViewport();
  });

  test("finds Energía with an unaccented settings query", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/settings");
    await page.getByRole("button", { name: "Secciones de ajustes", exact: true }).tap();
    const drawer = page.getByRole("dialog", { name: "Secciones de ajustes" });
    const search = drawer.getByRole("searchbox");
    await search.fill("energia");
    await expect(drawer.getByRole("button", { name: "Energía", exact: true })).toBeVisible();
    await search.press("Enter");
    await expect(page).toHaveURL(/section=energy/);
    await expect(drawer).toBeHidden();
    await expect(page.getByRole("button", { name: "Secciones de ajustes" })).toBeFocused();
    await expect(page.getByRole("tab", { name: "Energía", selected: true })).toBeInViewport();
  });

  test("reveals the migration form from the storage action", async ({ page }) => {
    await page.goto("/settings?section=storage");
    const plan = page.getByRole("button", { name: "Plan migration", exact: true });
    await plan.evaluate((el) => el.scrollIntoView({ block: "end" }));
    await plan.tap();
    await expect(page.getByRole("button", { name: "Refresh migration status" })).toBeInViewport({
      ratio: 1,
    });
  });

  test("opens the phone menu after scrolling to the last settings field", async ({ page }) => {
    await page.goto("/settings?section=design");
    const nav = page.getByRole("navigation", { name: "Navigation" });
    const field = page.getByRole("combobox", { name: "Display currency" });
    await field.scrollIntoViewIfNeeded();
    await expect(field).toBeInViewport({ ratio: 1 });
    await nav.getByRole("button", { name: "More" }).tap();
    const materials = page.getByRole("menuitem", { name: "Materials" });
    await materials.scrollIntoViewIfNeeded();
    await expect(materials).toBeInViewport({ ratio: 1 });
    await materials.tap();
    await expect(page.getByRole("heading", { level: 1, name: "Materials" })).toBeVisible();
    await expect(nav.getByRole("button", { name: "More" })).toHaveAttribute("aria-current", "page");
    await nav.getByRole("link", { name: "Home", exact: true }).tap();
    await expect(page).toHaveURL(/\/home$/);
  });
});

test.describe("Compact settings", () => {
  test("labels both local backup choices on a Spanish phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/settings?section=backup");
    const local = page.getByText("Almacenamiento local", { exact: true }).first();
    await local.scrollIntoViewIfNeeded();
    expect(await local.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    for (const kind of ["manuales", "automáticas"]) {
      const choice = page.getByRole("checkbox", {
        name: "Usar almacenamiento local para copias " + kind,
      });
      await expect(choice).toBeInViewport({ ratio: 1 });
    }
  });

  test("keeps settings reachable on a short landscape phone", async ({ page }) => {
    await page.setViewportSize({ width: 667, height: 320 });
    await page.goto("/settings?section=access");
    const action = page.getByRole("button", { name: "Create user", exact: true });
    await action.scrollIntoViewIfNeeded();
    await expect(action).toBeInViewport({ ratio: 1 });
  });

  test("keeps the selected tab visible through rotation", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto("/settings?section=about");
    await expect(page.getByRole("heading", { name: "About", exact: true })).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole("tab", { name: "About", selected: true })).toBeInViewport({
      ratio: 1,
    });
  });

  test("opens a distant setting from the phone section list", async ({ page }) => {
    await page.goto("/settings");
    const menu = page.getByRole("button", { name: "Settings sections", exact: true });
    await menu.click();
    const dialog = page.getByRole("dialog", { name: "Settings sections" });
    await dialog.getByRole("searchbox", { name: "Search settings" }).fill("about");
    await dialog.getByRole("button", { name: "About", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("heading", { name: "About", exact: true })).toBeVisible();
    await expect(page.getByRole("tab", { name: "About", selected: true })).toBeInViewport({
      ratio: 1,
    });
    await expect(menu).toBeFocused();
  });

  test("displays the full currency selection on a Spanish phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/settings?section=design");
    const currency = page.getByRole("combobox", { name: "Moneda mostrada" });
    await currency.scrollIntoViewIfNeeded();
    await expect(currency).toBeInViewport({ ratio: 1 });
    await page.evaluate(() => document.fonts.ready);
    expect(await currency.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(
      1,
    );
  });

  test("fits the three theme labels inside their phone controls", async ({ page }) => {
    await page.goto("/settings?section=design");
    const themes = page.getByRole("radiogroup", { name: "Theme", exact: true }).getByRole("radio");
    await expect(themes).toHaveCount(3);
    expect(
      await themes.evaluateAll((items) =>
        items.every((el) => el.scrollWidth <= el.clientWidth + 1),
      ),
    ).toBe(true);
    await themes.getByText("Dark", { exact: true }).click();
    await expect(page.getByRole("radio", { name: "Dark", exact: true })).toBeChecked();
  });

  test("fits the AI setup steps on a German phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "de"));
    await page.route("**/api/v1/config/ai-search", (route) =>
      route.fulfill({ json: searchConfiguration() }),
    );
    await page.route("**/api/v1/config/ai-search/generations", (route) =>
      route.fulfill({ json: [] }),
    );
    await page.route("**/api/v1/inference/models", (route) => route.fulfill({ json: [] }));
    await page.goto("/settings?section=ai-search");
    const steps = page
      .getByRole("list", { name: "Fortschritt der KI-Einrichtung" })
      .getByRole("listitem");
    await expect(steps).toHaveCount(3);
    expect(
      await steps.evaluateAll((items) => items.every((el) => el.scrollWidth <= el.clientWidth + 1)),
    ).toBe(true);
  });

  test("keeps the language menu in view when the phone turns", async ({ page }) => {
    await page.goto("/inbox");
    await page.getByRole("button", { name: "More", exact: true }).click();
    await page.getByRole("menuitem", { name: /Language: English/ }).click();
    const last = page.getByRole("menuitemradio", { name: "日本語" });
    await expect(last).toBeVisible();
    await page.setViewportSize({ width: 568, height: 320 });
    await expect(last).toBeInViewport({ ratio: 1 });
    await last.click({ trial: true });
  });
});
