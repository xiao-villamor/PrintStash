import { expect, type Locator, type Page } from "@playwright/test";
import { leaf } from "../../observer/judge.ts";
import type { World } from "../../observer/world.ts";
import type { Manner, Press } from "../act.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { escaped, parentOf } from "../names.ts";
import { homeOf } from "./models.ts";
import { select } from "./page.ts";
import {
  childOf,
  inside,
  onModel,
  TAGS,
  type LibraryPlace,
  type LibraryStep,
  type LibrarySteps,
} from "./steps.ts";

type Changes = Pick<
  LibrarySteps,
  | "move-several"
  | "undo-move"
  | "tag-several"
  | "undo-tag"
  | "delete-several"
  | "undo-delete"
  | "restore-several"
  | "purge-several"
>;
type Selected = { models: string[]; collections: string[]; from: string | null };

const MOST = 3;
const OFFERED_MS = 10_000;

const THINGS = { Move: "items?", Tag: "models?", Delete: String.raw`selected items?\?` };

/** How a dialog is called that is about these and no more, so a lost selection is noticed. */
export const titled = (what: keyof typeof THINGS, ...selected: string[][]) =>
  new RegExp(`^${what} ${selected.flat().length} ${THINGS[what]}$`);

const selection = (page: Page) => page.getByRole("main").locator("..");

/** Everything up to the button that moves what is selected. */
export async function moving(page: Page, { models, collections }: Selected, to: string | null) {
  await select(page, models, collections);
  await button(selection(page), "Move").click();
  const dialog = page.getByRole("dialog", { name: titled("Move", models, collections) });
  if (to === null) await dialog.getByText("None (root)", { exact: true }).click();
  else {
    await dialog.getByPlaceholder("Find destination").fill(leaf(to));
    await dialog
      .getByRole("option", { name: new RegExp(`^${escaped(to)} `) })
      .first()
      .click();
  }
  return button(dialog, "Move here");
}

async function tagging(page: Page, { models, tag }: { models: string[]; tag: string }) {
  await select(page, models, []);
  await button(selection(page), "Tag").click();
  const dialog = page.getByRole("dialog", { name: titled("Tag", models) });
  const search = dialog.getByPlaceholder("Search or create — press Enter");
  await search.fill(tag);
  await search.press("Enter");
  return button(dialog, "Apply");
}

async function deleting(page: Page, { models, collections }: Selected) {
  await select(page, models, collections);
  await button(selection(page), "Delete").click();
  return button(
    page.getByRole("dialog", { name: titled("Delete", models, collections) }),
    "Delete",
  );
}

async function takingBack(
  page: Page,
  { twice }: Manner,
  begin: () => Promise<Locator>,
): Promise<Press> {
  const undo = button(page.getByRole("region", { name: /^Messages/ }), "Undo");
  const confirm = await begin();
  await expect(undo).toHaveCount(0, { timeout: OFFERED_MS });
  await confirm.click();
  return {
    control: undo,
    press: () =>
      undo.evaluate((offered: HTMLElement, again) => {
        offered.click();
        if (again) offered.click();
      }, twice),
  };
}

const onlyThere = <Kept extends { models: string[]; from: string | null }>(
  offer: Kept,
  wanted: Kept,
): string[] | null => {
  const models = wanted.models.filter((name) => offer.models.includes(name));
  return offer.from === wanted.from && models.length ? models : null;
};

function stillThere(offer: Selected, wanted: Selected) {
  const models = wanted.models.filter((name) => offer.models.includes(name));
  const collections = wanted.collections.filter((name) => offer.collections.includes(name));
  const isAlike =
    offer.from === wanted.from &&
    models.length > 0 === wanted.models.length > 0 &&
    collections.length > 0 === wanted.collections.length > 0;
  return isAlike ? { models, collections } : null;
}

const fewer = <One extends { models: string[] }>(step: One): One[] =>
  step.models.length > 1
    ? step.models.map((name) => ({
        ...step,
        models: step.models.filter((other) => other !== name),
      }))
    : [];

const homes = (models: string[], world: World): LibraryPlace[] => [
  ...new Set(models.map((name) => homeOf(name, world))),
];

async function choose(page: Page, models: string[]) {
  for (const model of models)
    await page
      .getByRole("checkbox", { name: `Select deleted model ${model}`, exact: true })
      .setChecked(true);
}

/**
 * The acts on several things at once, by the selection in the Library and in Trash. To undo one
 * of them is a single step, because the page offers it for a few seconds only.
 */
export const severalActs: ActsOf<Changes> = {
  "move-several": {
    does: "change",
    weight: 9,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const possible = offer.to === wanted.to && stillThere(offer, wanted);
      return possible ? { ...wanted, ...possible } : null;
    },
    asks: ({ models, collections, to }) => ({
      do: "all",
      parts: [
        ...(models.length ? [{ do: "edit" as const, models, set: { collection: to } }] : []),
        ...collections.map((collection) => ({ do: "move-collection" as const, collection, to })),
      ],
    }),
    changes: ({ models, from, to }) => [inside(from), inside(to), ...models.map(onModel)],
    simpler: (step) => [
      ...(step.collections.length && step.models.length ? [{ ...step, collections: [] }] : []),
      ...fewer(step),
    ],
    prepare: async (page, step, { twice }) => clicking(await moving(page, step, step.to), twice),
  },
  "undo-move": {
    does: "change",
    weight: 5,
    canRefuse: false,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const models = onlyThere(offer, wanted);
      return models && offer.to === wanted.to ? { ...wanted, models } : null;
    },
    asks: ({ models, from, to }) => ({
      do: "all",
      parts: [
        { do: "edit", models, set: { collection: to } },
        { do: "edit", models, set: { collection: from } },
      ],
    }),
    changes: () => [],
    simpler: fewer,
    prepare: (page, step, manner) =>
      takingBack(page, manner, () => moving(page, { ...step, collections: [] }, step.to)),
  },
  "tag-several": {
    does: "change",
    weight: 7,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const models = onlyThere(offer, wanted);
      return models && offer.tag === wanted.tag ? { ...wanted, models } : null;
    },
    asks: ({ models, tag }) => ({ do: "tag", models, add: [tag], remove: [] }),
    changes: ({ models }) => models.map(onModel),
    simpler: fewer,
    prepare: async (page, step, { twice }) => clicking(await tagging(page, step), twice),
  },
  "undo-tag": {
    does: "change",
    weight: 4,
    canRefuse: false,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const models = onlyThere(offer, wanted);
      return models && offer.tag === wanted.tag ? { ...wanted, models } : null;
    },
    asks: ({ models, tag }) => ({
      do: "all",
      parts: [
        { do: "tag", models, add: [tag], remove: [] },
        ...models.map((name) => ({
          do: "tag" as const,
          models: [name],
          add: [],
          remove: [tag],
        })),
      ],
    }),
    changes: () => [],
    simpler: fewer,
    prepare: (page, step, manner) => takingBack(page, manner, () => tagging(page, step)),
  },
  "delete-several": {
    does: "change",
    weight: 4,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const possible = stillThere(offer, wanted);
      return possible && { ...wanted, ...possible };
    },
    asks: ({ models, collections }) => ({
      do: "all",
      parts: [
        ...(models.length ? [{ do: "delete" as const, models }] : []),
        ...collections.map((collection) => ({ do: "delete-collection" as const, collection })),
      ],
    }),
    changes: ({ from }) => [inside(from), { page: "trash" }],
    simpler: (step) => [
      ...(step.collections.length && step.models.length ? [{ ...step, collections: [] }] : []),
      ...fewer(step),
    ],
    prepare: async (page, step, { twice }) => clicking(await deleting(page, step), twice),
  },
  "undo-delete": {
    does: "change",
    weight: 5,
    canRefuse: false,
    where: ({ from }) => inside(from),
    fit: (offer, wanted) => {
      const models = onlyThere(offer, wanted);
      return models && { ...wanted, models };
    },
    asks: ({ models }) => ({
      do: "all",
      parts: [
        { do: "delete", models },
        ...models.map((name) => ({ do: "restore" as const, models: [name] })),
      ],
    }),
    changes: () => [{ page: "trash" }],
    simpler: fewer,
    prepare: (page, step, manner) =>
      takingBack(page, manner, () => deleting(page, { ...step, collections: [] })),
  },
  "restore-several": {
    does: "change",
    isAdministrators: true,
    weight: 5,
    where: () => ({ page: "trash" }),
    fit: (offer, { act, models: wanted }) => {
      const models = wanted.filter((name) => offer.models.includes(name));
      return models.length ? { act, models } : null;
    },
    asks: ({ models }) => ({
      do: "all",
      parts: models.map((name) => ({ do: "restore", models: [name] })),
    }),
    changes: ({ models }, world) => [...homes(models, world), ...models.map(onModel)],
    simpler: fewer,
    prepare: async (page, { models }, { twice }) => {
      await choose(page, models);
      return clicking(button(page, "Restore selected"), twice);
    },
  },
  "purge-several": {
    does: "change",
    isAdministrators: true,
    weight: 3,
    where: () => ({ page: "trash" }),
    fit: (offer, { act, models: wanted }) => {
      const models = wanted.filter((name) => offer.models.includes(name));
      return models.length ? { act, models } : null;
    },
    asks: ({ models }) => ({
      do: "all",
      parts: models.map((name) => ({ do: "purge", models: [name] })),
    }),
    changes: () => [],
    simpler: fewer,
    prepare: async (page, { models }, { twice }) => {
      await choose(page, models);
      await button(page, "Delete selected").click();
      return clicking(button(page, "Delete forever"), twice);
    },
  },
};

const unique = (names: string[]) =>
  names.filter((name) => names.indexOf(name) === names.lastIndexOf(name)).slice(0, MOST);

/** What can be done to several things in an open collection, or at the root of the Library. */
export function changesOfSeveral(world: World, here: string | null, serial: number): LibraryStep[] {
  const listed = world.models.filter(({ collection }) => collection === here);
  const models = unique(listed.map(({ name }) => name));
  const [folder] = world.collections.filter((path) => childOf(path, here));
  const targets = [null, ...world.collections].filter((path) => path !== here);
  const roomFor = (path: string) => {
    const possible = targets.filter(
      (to) =>
        !`${to ?? ""}/`.startsWith(`${path}/`) &&
        !world.collections.includes(to === null ? leaf(path) : `${to}/${leaf(path)}`),
    );
    return possible.length ? [possible[serial % possible.length]] : [];
  };
  const tag = TAGS.find((one) => listed.every(({ tags }) => !tags.includes(one)));
  const isSeveral = models.length > 1;
  const from = here;
  return [
    ...(isSeveral
      ? targets.flatMap((to): LibraryStep[] => [
          { act: "move-several", models, collections: [], from, to },
          { act: "undo-move", models, from, to },
        ])
      : []),
    ...(folder === undefined
      ? []
      : roomFor(folder).flatMap((to): LibraryStep[] => [
          { act: "move-several", models: [], collections: [folder], from, to },
          ...(models.length
            ? [
                {
                  act: "move-several" as const,
                  models: models.slice(0, 1),
                  collections: [folder],
                  from,
                  to,
                },
              ]
            : []),
        ])),
    ...(isSeveral && tag !== undefined
      ? [
          { act: "tag-several" as const, models, from, tag },
          { act: "undo-tag" as const, models, from, tag },
        ]
      : []),
    ...(isSeveral
      ? [
          { act: "delete-several" as const, models, collections: [], from },
          { act: "undo-delete" as const, models, from },
        ]
      : []),
    ...(folder === undefined || !models.length
      ? []
      : [
          {
            act: "delete-several" as const,
            models: models.slice(0, 1),
            collections: [folder],
            from: parentOf(folder) || null,
          },
        ]),
  ];
}

/** What can be done to several things in Trash, of which `names` can be told apart. */
export function changesOfSeveralInTrash(names: string[]): LibraryStep[] {
  const models = unique(names);
  if (models.length < 2) return [];
  return [
    { act: "restore-several", models },
    { act: "purge-several", models },
  ];
}
