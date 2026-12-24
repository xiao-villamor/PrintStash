/** Backup actions keep their whole translated label inside the page at phone and desktop widths. */
import { expect, test, type Locator } from "@playwright/test";
import { localeDefinitions } from "../../src/locales/catalogs";
import { useMockApi } from "./_setup";

useMockApi();

async function expectContained(action: Locator, frame: Locator) {
  await action.scrollIntoViewIfNeeded();
  const [box, bounds] = await Promise.all([action.boundingBox(), frame.boundingBox()]);
  if (!box || !bounds) throw new Error("The action and its frame must be visible");
  expect(box.x).toBeGreaterThanOrEqual(bounds.x);
  expect(box.x + box.width).toBeLessThanOrEqual(bounds.x + bounds.width);
  expect(await action.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
}

test.describe("Backup responsive layout", () => {
  for (const [locale, definition] of Object.entries(localeDefinitions)) {
    for (const viewport of [
      { width: 320, height: 844, theme: "dark" },
      { width: 1920, height: 1080, theme: "light" },
    ]) {
      test.describe(`${locale} ${viewport.width}px`, () => {
        const { messages } = definition;

        test.beforeEach(async ({ page }) => {
          await page.setViewportSize(viewport);
          await page.addInitScript(
            ({ locale, theme }) => {
              localStorage.setItem("printstash.locale", locale);
              localStorage.setItem("printstash.theme", theme);
            },
            { locale, theme: viewport.theme },
          );
          await page.goto("/settings?section=backup");
        });

        test("contains the backup actions in the status banner", async ({ page }) => {
          const status = page.getByRole("region", { name: messages["Backup status"], exact: true });
          for (const action of ["Upload backup", "Back up now"] as const)
            await expectContained(
              status.getByRole("button", { name: messages[action], exact: true }),
              status,
            );
        });

        test("keeps the save bar in view after a change", async ({ page }) => {
          await page
            .getByRole("switch", { name: messages["Back up every day"], exact: true })
            .click();
          const bar = page.getByRole("region", { name: messages["Unsaved changes"], exact: true });
          await expect(bar).toBeInViewport({ ratio: 1 });
          for (const action of ["Discard", "Save changes"] as const)
            await expectContained(
              bar.getByRole("button", { name: messages[action], exact: true }),
              bar,
            );
        });
      });
    }
  }
});
