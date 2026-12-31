import type { World } from "../../observer/world.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { idOf } from "./desk.ts";
import { homeOf } from "./models.ts";
import { deleted } from "./page.ts";
import { inside, isTop, onModel, type LibraryStep, type LibrarySteps } from "./steps.ts";

type Changes = Pick<LibrarySteps, "restore-collection" | "purge-collection" | "restore" | "purge">;

const inTrash = () => ({ page: "trash" as const });

/** The acts that take things out of Trash. */
export const trashActs: ActsOf<Changes> = {
  "restore-collection": {
    does: "change",
    isAdministrators: true,
    weight: 6,
    where: inTrash,
    asks: ({ collection }) => ({ do: "restore-collection", collection }),
    changes: ({ collection }) => [inside(null), inside(collection)],
    prepare: async (page, { collection }, { twice }) =>
      clicking(button(deleted(page, "collection", collection), "Restore"), twice),
  },
  "purge-collection": {
    does: "change",
    isAdministrators: true,
    weight: 2,
    where: inTrash,
    asks: ({ collection }) => ({ do: "purge-collection", collection }),
    changes: () => [],
    prepare: async (page, { collection }, { twice }) => {
      await button(deleted(page, "collection", collection), "Delete").click();
      return clicking(button(page, "Delete forever"), twice);
    },
  },
  restore: {
    does: "change",
    isAdministrators: true,
    weight: 6,
    where: inTrash,
    asks: ({ model }) => ({ do: "restore", models: [model] }),
    changes: ({ model }, world) => [homeOf(model, world), onModel(model)],
    prepare: async (page, { model }, { twice }) =>
      clicking(button(deleted(page, "model", model), "Restore"), twice),
    byColleague: async (desk, { model }) =>
      void (await desk.call("POST", `models/${idOf(desk, "trash", model)}/restore`)),
  },
  purge: {
    does: "change",
    isAdministrators: true,
    weight: 3,
    where: inTrash,
    asks: ({ model }) => ({ do: "purge", models: [model] }),
    changes: () => [],
    prepare: async (page, { model }, { twice }) => {
      await button(deleted(page, "model", model), "Delete").click();
      return clicking(button(page, "Delete forever"), twice);
    },
  },
};

/** The deleted Models of which the observer knows what they held. */
export const known = ({ trash }: World) => trash.filter(({ contents }) => contents !== null);

/** What can be changed in Trash. */
export const changesInTrash = (world: World): LibraryStep[] => [
  ...known(world).flatMap(({ name }) => [
    { act: "restore" as const, model: name },
    { act: "purge" as const, model: name },
  ]),
  ...world.trashedCollections
    .filter(({ collection }) => isTop(collection) && !world.collections.includes(collection))
    .flatMap(({ collection }) => [
      { act: "restore-collection" as const, collection },
      { act: "purge-collection" as const, collection },
    ]),
];
