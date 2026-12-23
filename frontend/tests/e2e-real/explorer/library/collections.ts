import { leaf } from "../../observer/judge.ts";
import type { World } from "../../observer/world.ts";
import { button, clicking, entering } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { artifact } from "../files.ts";
import { parentOf } from "../names.ts";
import { idOf } from "./desk.ts";
import { collectionName, rowOf, tree } from "./page.ts";
import {
  childOf,
  inside,
  isTop,
  NOUNS,
  onModel,
  TAGS,
  type LibraryStep,
  type LibrarySteps,
} from "./steps.ts";

type Changes = Pick<
  LibrarySteps,
  | "create-collection"
  | "rename-collection"
  | "delete-collection"
  | "describe-collection"
  | "tag-collection"
>;

/** The acts that change collections in the Library. */
export const collectionActs: ActsOf<Changes> = {
  "create-collection": {
    does: "change",
    weight: 4,
    makes: true,
    where: ({ collection }) => inside(parentOf(collection)),
    fit: (offer, wanted) => {
      if (offer.taken !== wanted.taken) return null;
      if (offer.taken) return { ...wanted, collection: offer.collection };
      return parentOf(offer.collection) === parentOf(wanted.collection) ? wanted : null;
    },
    asks: ({ collection }) => ({ do: "create-collection", collection }),
    isRefused: ({ taken }) => taken,
    changes: ({ collection }) => [inside(parentOf(collection))],
    prepare: async (page, { collection }, { twice }) => {
      await button(page.getByRole("main"), "New collection").first().click();
      await collectionName(page).fill(leaf(collection));
      return entering(collectionName(page), twice);
    },
    repeat: async (page) =>
      (await collectionName(page).isVisible()) ? entering(collectionName(page), false) : null,
    byColleague: async ({ call }, { collection }) =>
      void (await call("POST", "collections", JSON.stringify({ name: collection }))),
  },
  "rename-collection": {
    does: "change",
    weight: 5,
    where: ({ collection }) => inside(collection),
    leaves: () => null,
    fit: ({ collection }, wanted) => (collection === wanted.collection ? wanted : null),
    asks: ({ collection, to }) => ({ do: "rename-collection", collection, to }),
    changes: ({ collection }, { models }) => [
      inside(parentOf(collection)),
      ...models.filter((model) => model.collection === collection).map(({ name }) => onModel(name)),
    ],
    renames: ({ collection, to }) => ({
      what: "collection",
      from: collection,
      to: [parentOf(collection), to].filter(Boolean).join("/"),
    }),
    prepare: async (page, { collection, to }, { twice }) => {
      await button(page.getByRole("main"), `Rename ${leaf(collection)}`).click();
      await collectionName(page).fill(to);
      return entering(collectionName(page), twice);
    },
  },
  "describe-collection": {
    does: "change",
    weight: 5,
    where: ({ collection }) => inside(collection),
    fit: ({ collection }, wanted) => (collection === wanted.collection ? wanted : null),
    asks: ({ collection, text }) => ({
      do: "about-collection",
      collection,
      set: { description: text },
    }),
    changes: ({ collection }) => [inside(collection)],
    prepare: async (page, { text }, { twice }) => {
      const main = page.getByRole("main");
      await button(main, "Add a description").or(button(main, "Edit")).click();
      const draft = page.getByRole("dialog", { name: "Description" });
      await draft.getByRole("textbox").fill(text);
      return clicking(button(draft, "Save"), twice);
    },
  },
  "tag-collection": {
    does: "change",
    weight: 5,
    canDouble: false,
    where: ({ collection }) => inside(collection),
    asks: ({ collection, tags, tag, on }) => ({
      do: "about-collection",
      collection,
      set: { tags: on ? [...tags, tag] : tags.filter((one) => one !== tag) },
    }),
    fit: (offer, wanted) =>
      offer.collection === wanted.collection && offer.tags.includes(wanted.tag) !== wanted.on
        ? { ...wanted, tags: offer.tags }
        : null,
    changes: ({ collection }) => [inside(collection)],
    prepare: async (page, { tag, on }) => {
      const main = page.getByRole("main");
      if (!on) return clicking(button(main, `Remove tag ${tag}`), false);
      const draft = main.getByRole("textbox", { name: "New tag" });
      if (!(await draft.isVisible())) await button(main, "Add tag").click();
      await draft.fill(tag);
      return entering(draft, false);
    },
  },
  "delete-collection": {
    does: "change",
    weight: 3,
    where: (_step, { listOpen }) => inside(listOpen),
    asks: ({ collection }) => ({ do: "delete-collection", collection }),
    changes: () => [inside(null), { page: "trash" }],
    prepare: async (page, { collection }, { twice }) => {
      const row = await rowOf(page, collection);
      await row.focus();
      await button(row.locator(".."), "Delete collection").click();
      return clicking(button(tree(page), "Delete"), twice);
    },
    byColleague: async (desk, { collection }) =>
      void (await desk.call(
        "DELETE",
        `collections/${idOf(desk, "collection", collection)}?recursive=true`,
      )),
  },
};

function changesOfCollection(world: World, collection: string, serial: number): LibraryStep[] {
  const { tags = [] } = world.about?.find((one) => one.collection === collection) ?? {};
  const tag = TAGS.find((one) => !tags.includes(one));
  return [
    { act: "rename-collection", collection, to: `shelf ${serial}` },
    { act: "describe-collection", collection, text: `Shelf of step ${serial}` },
    ...(tag === undefined
      ? []
      : [{ act: "tag-collection" as const, collection, tags, tag, on: true }]),
    ...tags
      .slice(0, 1)
      .map((one) => ({ act: "tag-collection" as const, collection, tags, tag: one, on: false })),
  ];
}

/** What can be changed in the Library with a collection open, or at its root. */
export function changesInLibrary(world: World, here: string | null, serial: number): LibraryStep[] {
  const within = here === null ? "" : `${here}/`;
  const siblings = world.collections.filter((path) => childOf(path, here));
  const model = `${NOUNS[serial % NOUNS.length]} ${serial}`;
  const held = world.models.flatMap(({ files }) =>
    files.filter(({ name }) => name.endsWith(".gcode")),
  );
  return [
    { act: "create-collection", collection: `${within}shelf ${serial}`, taken: false },
    ...siblings
      .slice(0, 1)
      .map((collection) => ({ act: "create-collection" as const, collection, taken: true })),
    { act: "upload", model, collection: here, files: [artifact(`${model}.gcode`)] },
    {
      act: "upload",
      model,
      collection: here,
      files: [artifact(`${model}.gcode`), artifact(`${model}.stl`)],
    },
    ...held
      .slice(0, 2)
      .map((file) => ({ act: "upload" as const, model, collection: here, files: [file] })),
    ...(here === null ? [] : changesOfCollection(world, here, serial)),
    ...world.collections
      .filter(isTop)
      .map((collection) => ({ act: "delete-collection" as const, collection })),
  ];
}
