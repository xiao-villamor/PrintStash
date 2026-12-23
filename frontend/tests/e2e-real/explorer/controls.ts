import type { Locator, Page } from "@playwright/test";
import type { Press } from "./act.ts";

/** A button by its exact name. */
export const button = (from: Page | Locator, name: string | RegExp) =>
  from.getByRole("button", { name, exact: true });

/** A page in the main navigation. */
export const link = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Navigation" }).getByRole("link", { name, exact: true });

/** Open a section of the settings, which the menu of the user leads to. */
export async function openSettings(page: Page, section: string) {
  await button(page, /^My workspace/).click();
  await page.getByRole("menuitem", { name: "Settings", exact: true }).click();
  await button(page.getByRole("navigation", { name: "Settings sections" }), section).click();
}

/** Everything that lies over the page. */
export const overlay = (page: Page) =>
  page.getByRole("dialog").or(page.getByRole("alertdialog")).or(page.getByRole("menu"));

/** The last press of a step, on a button. */
export const clicking = (target: Locator, twice: boolean): Press => ({
  press: () => (twice ? target.dblclick() : target.click()),
});

/** The last press of a step, in a field. */
export const entering = (target: Locator, twice: boolean): Press => ({
  press: async () => {
    await target.press("Enter");
    if (twice) await target.press("Enter", { timeout: 200 }).catch(() => undefined);
  },
});
