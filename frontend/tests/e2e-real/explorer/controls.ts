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

const BARRED_MS = 3_000;

/** The page took away what the user was about to press, because they lost the right to it. */
export class Prevented extends Error {}

/**
 * Press what the page may have taken away from its user meanwhile, and throw `Prevented` if it
 * did: the control is gone, hidden or disabled. One that is there and does not answer is a
 * failure of the page like any other, so its own error is thrown.
 */
export async function pressIfPossible(
  page: Pick<Page, "setDefaultTimeout">,
  { press, control }: Press,
  usualMs: number,
): Promise<void> {
  if (!control) throw new Error("Nothing on the page is pressed, so nobody can take it away");
  const wasVisible = (await control.count()) === 1 && (await control.isVisible());
  page.setDefaultTimeout(BARRED_MS);
  try {
    await press();
  } catch (error) {
    const isThere =
      (await control.count()) > 0 &&
      !(wasVisible && !(await control.isVisible())) &&
      !(await control.isDisabled());
    if (isThere) throw error;
    throw new Prevented("The page no longer lets its user do this", { cause: error });
  } finally {
    page.setDefaultTimeout(usualMs);
  }
}

/** The last press of a step, on a button. */
export const clicking = (target: Locator, twice: boolean): Press => ({
  control: target,
  press: () => (twice ? target.dblclick() : target.click()),
});

/** The last press of a step, in a field. */
export const entering = (target: Locator, twice: boolean): Press => ({
  control: target,
  press: async () => {
    await target.press("Enter");
    if (twice) await target.press("Enter", { timeout: 200 }).catch(() => undefined);
  },
});
