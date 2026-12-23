import type { Page } from "@playwright/test";
import { leaf } from "../../observer/judge.ts";
import type { World } from "../../observer/world.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { artifact, contentOf } from "../files.ts";
import { escaped, parentOf } from "../names.ts";
import { details } from "./page.ts";
import { childOf, inside, onModel, type LibraryStep, type LibrarySteps } from "./steps.ts";

type Changes = Pick<
  LibrarySteps,
  "cover-model" | "uncover-model" | "cover-collection" | "uncover-collection"
>;

const picture = (name: string) => ({ name, mimeType: "image/png", buffer: contentOf(name) });

async function openModelCover(page: Page) {
  await button(page, "Edit details").click();
  await button(details(page), "Edit cover").click();
  return page.getByRole("dialog", { name: "Model cover" });
}

async function openCollectionCover(page: Page, collection: string, tab: string) {
  const folder = button(
    page.getByRole("main"),
    new RegExp(`^${escaped(leaf(collection))} \\d+ models?$`),
  );
  await folder.click({ button: "right" });
  await page.getByRole("menuitem", { name: "Edit cover", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Edit collection cover" });
  await dialog.getByRole("tab", { name: tab, exact: true }).click();
  return dialog;
}

/** The acts that choose the picture of a Model or of a collection, or give it up. */
export const coverActs: ActsOf<Changes> = {
  "cover-model": {
    does: "change",
    weight: 4,
    canDouble: false,
    where: ({ model }) => onModel(model),
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model }) => ({ do: "edit", models: [model], set: { cover: "new" } }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page, { image }) => {
      const dialog = await openModelCover(page);
      const input = dialog.locator('input[type="file"]');
      return { control: input, press: () => input.setInputFiles(picture(image.name)) };
    },
    overtaking: ({ model }) => ({ act: "describe", model, text: "By a colleague" }),
  },
  "uncover-model": {
    does: "change",
    weight: 3,
    canDouble: false,
    where: ({ model }) => onModel(model),
    asks: ({ model }) => ({ do: "edit", models: [model], set: { cover: null } }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page) =>
      clicking(button(await openModelCover(page), "Reset to automatic"), false),
    overtaking: ({ model }) => ({ act: "describe", model, text: "By a colleague" }),
  },
  "cover-collection": {
    does: "change",
    weight: 4,
    where: ({ collection }) => inside(parentOf(collection)),
    fit: ({ collection }, wanted) => (collection === wanted.collection ? wanted : null),
    asks: ({ collection, image }) => ({
      do: "about-collection",
      collection,
      set: { cover: image.sha256 },
    }),
    changes: ({ collection }) => [inside(parentOf(collection))],
    prepare: async (page, { collection, image }, { twice }) => {
      const dialog = await openCollectionCover(page, collection, "Upload image");
      await dialog.locator('input[type="file"]').setInputFiles(picture(image.name));
      return clicking(button(dialog, "Save cover"), twice);
    },
  },
  "uncover-collection": {
    does: "change",
    weight: 3,
    where: ({ collection }) => inside(parentOf(collection)),
    asks: ({ collection }) => ({ do: "about-collection", collection, set: { cover: null } }),
    changes: ({ collection }) => [inside(parentOf(collection))],
    prepare: async (page, { collection }, { twice }) => {
      const dialog = await openCollectionCover(page, collection, "Automatic");
      return clicking(button(dialog, "Save cover"), twice);
    },
  },
};

const pictured = (serial: number) => artifact(`cover ${serial}.png`);

/** What can be done to the picture of a Model on its page. */
export function coversOfModel(world: World, name: string, serial: number): LibraryStep[] {
  const model = world.models.find((entry) => entry.name === name);
  if (!model) return [];
  return [
    { act: "cover-model", model: name, image: pictured(serial) },
    ...(model.cover ? [{ act: "uncover-model" as const, model: name }] : []),
  ];
}

/** What can be done to the pictures of the collections that are listed here. */
export const coversOfCollections = (
  world: World,
  here: string | null,
  serial: number,
): LibraryStep[] =>
  world.collections
    .filter((path) => childOf(path, here))
    .flatMap((collection) => [
      { act: "cover-collection", collection, image: pictured(serial) },
      ...(world.about?.find((one) => one.collection === collection)?.cover
        ? [{ act: "uncover-collection" as const, collection }]
        : []),
    ]);
