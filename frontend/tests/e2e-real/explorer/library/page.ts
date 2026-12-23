import type { Locator, Page } from "@playwright/test";
import { leaf } from "../../observer/judge.ts";
import { button, link } from "../controls.ts";
import { escaped } from "../names.ts";

const DRAWN_MS = 3_000;

/** The sidebar of the Library, which a search takes the place of. */
export const tree = (page: Page) =>
  page.getByRole("complementary", { name: "Library", exact: true });

/** The row of a collection in the sidebar, which is brought back if it is not there. */
export async function rowOf(page: Page, collection: string): Promise<Locator> {
  const shown = tree(page).waitFor({ timeout: DRAWN_MS });
  await shown.catch(() => link(page, "Library").click());
  return tree(page).getByRole("treeitem", { name: collection, exact: true });
}

export const card = (page: Page, model: string) =>
  page
    .getByRole("main")
    .getByRole("article")
    .filter({ has: page.getByRole("checkbox", { name: `Select ${model}`, exact: true }) });

/** The row of something in Trash. */
export const deleted = (page: Page, kind: "model" | "collection", name: string) =>
  page.getByRole("checkbox", { name: `Select deleted ${kind} ${name}`, exact: true }).locator("..");

export const details = (page: Page) => page.getByRole("dialog", { name: "Edit Model details" });

export const collectionName = (page: Page) =>
  page
    .getByRole("dialog", { name: "New collection", exact: true })
    .getByRole("textbox", { name: "Name", exact: true })
    .or(page.getByRole("textbox", { name: "Collection name", exact: true }));

export const title = (page: Page) =>
  page.getByRole("main").getByRole("textbox", { name: "Model name", exact: true });

/** Choose a collection in the details of a Model, which is `held` by one of some. */
export async function pickCollection(page: Page, held: (string | null)[], to: string | null) {
  const names = held.flatMap((path) => (path === null ? ["None"] : [path, leaf(path)]));
  const now = new RegExp(`^(?:${names.map(escaped).join("|")})$`);
  await button(details(page), now).click();
  const option = to === null ? /^None$/ : new RegExp(`^${escaped(to)} \\(\\d+\\)$`);
  await page
    .getByRole("listbox", { name: "Collections" })
    .getByRole("option", { name: option })
    .click();
}
