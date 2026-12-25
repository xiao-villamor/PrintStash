import { leaf } from "../../observer/judge.ts";
import { button, link } from "../controls.ts";
import type { ActsOf, Situation } from "../domains.ts";
import { escaped } from "../names.ts";
import { card, details, rowOf, tree } from "./page.ts";
import {
  childOf,
  inside,
  isTop,
  NOUNS,
  onModel,
  type LibraryStep,
  type LibrarySteps,
} from "./steps.ts";

type Looks = Pick<
  LibrarySteps,
  | "open-library"
  | "open-collection"
  | "open-model"
  | "open-trash"
  | "search"
  | "find"
  | "filter-favorites"
  | "clear-filters"
  | "abandon-edit"
>;

/** The acts of the Library that change nothing. */
export const looks: ActsOf<Looks> = {
  "open-library": {
    does: "look",
    weight: 5,
    leadsTo: () => inside(null),
    look: async (page) => {
      const root = button(tree(page).getByRole("tree"), "Library");
      if (!(await root.isVisible())) await link(page, "Library").click();
      return root.click();
    },
  },
  "open-collection": {
    does: "look",
    weight: 6,
    leadsTo: ({ collection }) => inside(collection),
    look: async (page, { collection }) => {
      if (isTop(collection)) return (await rowOf(page, collection)).click();
      const folder = new RegExp(`^${escaped(leaf(collection))} \\d+ models?$`);
      return button(page.getByRole("main"), folder).click();
    },
  },
  "open-model": {
    does: "look",
    weight: 10,
    where: ({ model }, { homeOf }) => inside(homeOf(model)),
    leadsTo: ({ model }) => onModel(model),
    look: async (page, { model }) => {
      await card(page, model).hover();
      return card(page, model).getByRole("link", { name: "Open full page" }).click();
    },
  },
  "open-trash": {
    does: "look",
    weight: 5,
    leadsTo: () => ({ page: "trash" }),
    look: (page) => link(page, "Trash").click(),
  },
  search: {
    does: "look",
    weight: 1,
    fit: (_offer, wanted) => wanted,
    look: async (page, { text }) => {
      await link(page, "Search").click();
      await page
        .getByRole("searchbox")
        .or(page.getByRole("combobox", { name: /^Search/ }))
        .first()
        .fill(text);
      return page.keyboard.press("Enter");
    },
  },
  find: {
    does: "look",
    weight: 1,
    fit: (_offer, wanted) => wanted,
    look: async (page, { text }) => {
      await page.keyboard.press("Control+f");
      await page
        .getByRole("search", { name: "Find in collection" })
        .getByRole("textbox")
        .fill(text);
      return page.keyboard.press("Escape");
    },
  },
  "filter-favorites": {
    does: "look",
    weight: 1,
    look: async (page) => {
      await button(page.getByRole("main"), /^Filters(?: \d+)?$/)
        .last()
        .click();
      await page
        .getByRole("dialog", { name: "Filter Models" })
        .getByRole("switch", { name: "Favorites" })
        .click();
      return page.keyboard.press("Escape");
    },
  },
  "clear-filters": {
    does: "look",
    weight: 4,
    look: (page) => button(page.getByRole("main"), "Clear all").click(),
  },
  "abandon-edit": {
    does: "look",
    weight: 1,
    where: ({ model }) => onModel(model),
    look: async (page) => {
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Description" }).fill("Never saved");
      return button(details(page), "Cancel").click();
    },
  },
};

/** The pages that the navigation opens from anywhere. Only an administrator is led to Trash. */
export const doors = ({ world }: Situation): LibraryStep[] => [
  { act: "open-library" },
  ...(world.person ? [] : [{ act: "open-trash" as const }]),
];

/** What the user can look at from the open page. */
export function looksAt({ world, place, serial }: Situation): LibraryStep[] {
  const here = place.page === "library" ? place.collection : null;
  const listed = place.page === "library" && !place.filtered;
  return [
    { act: "search", text: NOUNS[serial % NOUNS.length] },
    ...(listed || place.page === "model"
      ? world.collections
          .filter((path) => (isTop(path) || (listed && childOf(path, here))) && path !== here)
          .map((collection) => ({ act: "open-collection" as const, collection }))
      : []),
    ...(listed
      ? [
          ...world.models
            .filter(({ collection }) => collection === here)
            .map(({ name }) => ({ act: "open-model" as const, model: name })),
          { act: "find" as const, text: NOUNS[serial % NOUNS.length] },
          { act: "filter-favorites" as const },
        ]
      : []),
    ...(place.page === "library" && place.filtered ? [{ act: "clear-filters" as const }] : []),
    ...(place.page === "model" ? [{ act: "abandon-edit" as const, model: place.model }] : []),
  ];
}
