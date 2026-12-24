/** Giving a person collections must stay legible and reachable at every width and in every language. */
import { expect, test } from "@playwright/test";
import { localeDefinitions } from "../../src/locales/catalogs";
import { aUser } from "../../src/test-support/account";
import { aCollectionNode, aCollectionPage } from "../../src/test-support/factories";
import { collectPageProblems, useMockApi } from "./_setup";

useMockApi();

const collections = Array.from({ length: 12 }, (_, index) =>
  aCollectionNode({
    id: index + 1,
    name: `Workshop ${index + 1}`,
    path: `workshop-${index + 1}`,
    display_path: `Workshop ${index + 1}`,
  }),
);

const viewports = [
  { width: 320, height: 844, theme: "dark" },
  { width: 1024, height: 768, theme: "light" },
  { width: 1920, height: 1080, theme: "dark" },
];

test.describe("Collections of a person", () => {
  for (const [locale, definition] of Object.entries(localeDefinitions)) {
    for (const viewport of viewports) {
      test(`adds a collection in ${locale} at ${viewport.width}`, async ({ page }) => {
        const { messages } = definition;
        await page.setViewportSize(viewport);
        await page.addInitScript(
          ({ locale, theme }) => {
            localStorage.setItem("printstash.locale", locale);
            localStorage.setItem("printstash.theme", theme);
          },
          { locale, theme: viewport.theme },
        );
        await page.route("**/api/v1/admin/users", (route) =>
          route.fulfill({ json: [aUser({ id: 2, username: "maker", is_superuser: false })] }),
        );
        await page.route("**/api/v1/collections/search?*", (route) =>
          route.fulfill({ json: aCollectionPage(collections) }),
        );
        await page.route("**/api/v1/admin/users/2/printers", (route) =>
          route.fulfill({ json: [] }),
        );
        const added: unknown[] = [];
        await page.route("**/api/v1/admin/users/2/collections**", (route) => {
          if (route.request().method() === "GET")
            return route.fulfill({ json: { items: [], next_cursor: null } });
          added.push(route.request().postDataJSON());
          return route.fulfill({ json: null });
        });
        const problems = await collectPageProblems(page);
        await page.goto("/settings?section=access&user=2");

        await page
          .getByRole("group", { name: messages["Collections"], exact: true })
          .getByRole("button", { name: messages["Add collections"], exact: true })
          .click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toHaveCSS("opacity", "1");
        const search = dialog.getByRole("searchbox");
        const icon = (await search.locator("xpath=preceding-sibling::*[1]").boundingBox())!;
        const field = (await search.boundingBox())!;
        const textInset = await search.evaluate((input) =>
          Number.parseFloat(getComputedStyle(input).paddingLeft),
        );
        expect(field.x + textInset).toBeGreaterThan(icon.x + icon.width);
        const last = dialog.getByRole("checkbox", { name: "Workshop 12", exact: true });
        await last.scrollIntoViewIfNeeded();
        await last.check();
        const label = messages["access.addCollections"];
        const confirm = dialog.getByRole("button", {
          name: ("one" in label ? label.one : label.other).replace("{count}", "1"),
          exact: true,
        });
        await expect(confirm).toBeInViewport({ ratio: 1 });
        const box = (await dialog.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
        expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(
          1,
        );
        await page.screenshot({
          path: test.info().outputPath("add-collections.png"),
          animations: "disabled",
        });
        await confirm.click();

        await expect(dialog).toBeHidden();
        expect(added).toEqual([{ collection_ids: [12], role: "view", include_descendants: true }]);
        expect(problems).toEqual([]);
      });
    }
  }
});
