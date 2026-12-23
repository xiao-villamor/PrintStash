import type { Page } from "@playwright/test";
import { button, clicking, entering } from "../controls.ts";
import type { ActsOf, Situation } from "../domains.ts";
import type { LibraryStep, LibrarySteps } from "./steps.ts";

type Changes = Pick<LibrarySteps, "save-view" | "rename-view" | "delete-view">;

const MOST = 3;

async function managing(page: Page) {
  const pane = page.getByRole("complementary", { name: "Saved views", exact: true });
  if (!(await pane.isVisible()))
    await button(page.getByRole("navigation", { name: "Navigation" }), "Saved views").click();
  await button(pane, "Manage saved views").click();
  return page.getByRole("dialog", { name: "Saved views", exact: true });
}

const viewName = (page: Page) => page.getByRole("textbox", { name: "View name", exact: true });

/** The acts on the views that a user saved of the Library, which are theirs alone. */
export const viewActs: ActsOf<Changes> = {
  "save-view": {
    does: "change",
    weight: 3,
    isPersonal: true,
    makes: true,
    fit: (_offer, wanted) => wanted,
    asks: ({ view }) => ({ do: "save-view", view }),
    changes: () => [],
    prepare: async (page, { view }, { twice }) => {
      await button(await managing(page), "Save current view").click();
      await viewName(page).fill(view);
      return entering(viewName(page), twice);
    },
  },
  "rename-view": {
    does: "change",
    weight: 3,
    isPersonal: true,
    fit: ({ view }, wanted) => (view === wanted.view ? wanted : null),
    asks: ({ view, to }) => ({ do: "rename-view", view, to }),
    changes: () => [],
    prepare: async (page, { view, to }, { twice }) => {
      await button(await managing(page), `Rename ${view}`).click();
      await viewName(page).fill(to);
      return entering(viewName(page), twice);
    },
  },
  "delete-view": {
    does: "change",
    weight: 3,
    isPersonal: true,
    asks: ({ view }) => ({ do: "delete-view", view }),
    changes: () => [],
    prepare: async (page, { view }, { twice }) => {
      await button(await managing(page), `Delete ${view}`).click();
      const dialog = page.getByRole("dialog", { name: "Delete saved view?" });
      return clicking(button(dialog, "Delete"), twice);
    },
  },
};

/**
 * What can be done to the saved views. No event tells a page of a new one, so what another tab
 * saved is not there until the page is loaded again. The page should ask again for what it saved
 * without an answer, and open cases of the corpus say that it does not.
 */
export function changesOfViews({ world, serial, tabs }: Situation): LibraryStep[] {
  const { views = [] } = world;
  const [view] = views;
  return [
    ...(views.length < MOST ? [{ act: "save-view" as const, view: `view ${serial}` }] : []),
    ...(view === undefined || tabs > 1
      ? []
      : [
          { act: "rename-view" as const, view, to: `view ${serial}` },
          { act: "delete-view" as const, view },
        ]),
  ];
}
