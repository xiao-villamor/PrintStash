import type { Locator, Page } from "@playwright/test";
import type { Desk, Press } from "../act.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { contentOf } from "../files.ts";
import { idOf } from "../library/desk.ts";
import { card, deleted } from "../library/page.ts";
import { inside } from "../library/steps.ts";
import { escaped } from "../names.ts";
import type { SetPlace, SetSteps } from "./steps.ts";

const CONTRACT = { "X-PrintStash-Edit-Contract": "conditional-v1" };
const IMAGES = 'input[type="file"][accept="image/png,image/jpeg,image/webp"]';

const onSet = ({ set }: { set: string }): SetPlace => ({ page: "set", set });
const inTrash = () => ({ page: "trash" as const });
const main = (page: Page) => page.getByRole("main");

async function giveUpEdit(page: Page) {
  const open = button(main(page), "Edit multipart set").or(button(main(page), "Add a part"));
  const giveUp = button(main(page), "Cancel");
  await open.or(giveUp).first().waitFor();
  if (await giveUp.isVisible()) await giveUp.click();
}

async function editing(page: Page) {
  await giveUpEdit(page);
  await button(main(page), "Edit multipart set").click();
}

const partOf = (page: Page, part: string): Locator =>
  main(page)
    .getByRole("group")
    .filter({ has: button(page, `Move piece up: ${part}`) });

async function picking(page: Page, model: string) {
  const dialog = page.getByRole("dialog", { name: "Choose existing models" });
  await dialog.getByRole("textbox", { name: "Search existing models" }).fill(model);
  await dialog.getByRole("button", { name: model, exact: true }).click();
  await button(dialog, /^Add (?:parts|variants) \(1\)$/).click();
}

const saving = (page: Page, twice: boolean): Press =>
  clicking(button(main(page), "Save changes"), twice);

async function savingAgain(page: Page): Promise<Press | null> {
  const review = button(main(page), "Review latest version");
  if (!(await review.isVisible())) {
    const save = button(main(page), "Save changes");
    return (await save.isVisible()) ? clicking(save, false) : null;
  }
  await review.click();
  const latest = page.getByRole("dialog", { name: "Latest saved version" });
  return clicking(button(latest, "Save my draft against this version"), false);
}

/** The identity of a multipart set that the colleague knows by its name. */
export function setIn({ stored }: Desk, name: string, trashed = false): number {
  const found = (trashed ? stored.setTrash : stored.sets)?.find((one) => one.name === name);
  if (!found) throw new Error(`The colleague finds no multipart set ${name}`);
  return found.id;
}

type Change = { name?: string; description?: string; collection_id?: number | null };

async function change(desk: Desk, set: string, to: Change): Promise<void> {
  const path = `multipart-models/${setIn(desk, set)}`;
  const tag = (await desk.call("GET", path)).headers.get("ETag") ?? "";
  await desk.call("PATCH", path, JSON.stringify(to), { "If-Match": tag, ...CONTRACT });
}

const described = ({ set }: { set: string }) => ({
  act: "describe-set" as const,
  set,
  text: "By a colleague",
});

const sameSet = <Step extends { set: string }>({ set }: Step, wanted: Step): Step | null =>
  set === wanted.set ? wanted : null;

/** The acts on multipart sets, on their own page, on their card and in Trash. */
export const setActs: ActsOf<SetSteps> = {
  "open-set": {
    does: "look",
    weight: 8,
    where: ({ collection }) => inside(collection),
    leadsTo: onSet,
    look: (page, { set }) =>
      card(page, set)
        .getByRole("link", { name: new RegExp(escaped(set)) })
        .first()
        .click(),
  },
  "new-set": {
    does: "change",
    weight: 10,
    makes: true,
    where: ({ collection }) => inside(collection),
    leaves: onSet,
    fit: (offer, wanted) =>
      offer.collection === wanted.collection &&
      wanted.models.every((name) => offer.models.includes(name))
        ? wanted
        : null,
    asks: ({ set, collection, description, models }) => ({
      do: "add-set",
      set,
      collection,
      description,
      models,
    }),
    changes: ({ set, collection }) => [inside(collection), onSet({ set })],
    simpler: (step) =>
      step.models.length > 1
        ? step.models.map((model) => ({
            ...step,
            models: step.models.filter((other) => other !== model),
          }))
        : [],
    prepare: async (page, { set, description, models }, { twice }) => {
      await button(main(page), "New multipart set").first().click();
      const dialog = page.getByRole("dialog", { name: "New multipart set" });
      await dialog.getByRole("textbox", { name: "Name", exact: true }).fill(set);
      await dialog
        .getByRole("textbox", { name: "Description (optional)", exact: true })
        .fill(description);
      for (const model of models) {
        await dialog.getByRole("textbox", { name: "Search existing models" }).fill(model);
        await dialog.getByRole("button", { name: model, exact: true }).click();
      }
      return clicking(button(dialog, "Create multipart set"), twice);
    },
    repeat: async (page) => {
      const create = button(page, "Create multipart set");
      return (await create.isVisible()) ? clicking(create, false) : null;
    },
    byColleague: async (desk, { set, collection, description, models }) => {
      const body = {
        name: set,
        description,
        collection_id: collection === null ? null : idOf(desk, "collection", collection),
        parts: models.map((model) => ({
          name: model,
          quantity: 1,
          choices: [{ model_id: idOf(desk, "model", model) }],
        })),
      };
      await desk.call("POST", "multipart-models", JSON.stringify(body));
    },
  },
  "rename-set": {
    does: "change",
    weight: 6,
    where: onSet,
    leaves: ({ to }) => onSet({ set: to }),
    fit: sameSet,
    asks: ({ set, to }) => ({ do: "edit-set", set, to: { name: to } }),
    changes: ({ to }) => [onSet({ set: to })],
    renames: ({ set, to }) => ({ what: "multipart set", from: set, to }),
    prepare: async (page, { to }, { twice }) => {
      await editing(page);
      await main(page).getByRole("textbox", { name: "Name", exact: true }).fill(to);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
    byColleague: (desk, { set, to }) => change(desk, set, { name: to }),
  },
  "describe-set": {
    does: "change",
    weight: 5,
    where: onSet,
    fit: sameSet,
    asks: ({ set, text }) => ({ do: "edit-set", set, to: { description: text } }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { text }, { twice }) => {
      await editing(page);
      await main(page).getByRole("textbox", { name: "Description", exact: true }).fill(text);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: ({ set }) => ({ act: "rename-set", set, to: `${set} by a colleague` }),
    byColleague: (desk, { set, text }) => change(desk, set, { description: text }),
  },
  "add-part": {
    does: "change",
    weight: 9,
    where: onSet,
    fit: ({ set, model }, wanted) => (set === wanted.set && model === wanted.model ? wanted : null),
    asks: ({ set, model, part }) => ({
      do: "compose-set",
      set,
      change: { add: model, to: null, name: part },
    }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { model, part }, { twice }) => {
      const first = button(main(page), "Add a part");
      const another = button(main(page), "Add another part");
      const edit = button(main(page), "Edit multipart set");
      await first
        .or(edit)
        .or(button(main(page), "Cancel"))
        .first()
        .waitFor();
      if (!(await first.isVisible())) await editing(page);
      await first.or(another).first().click();
      await picking(page, model);
      await main(page).getByRole("textbox", { name: "Part name" }).last().fill(part);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
  },
  "add-variant": {
    does: "change",
    weight: 7,
    where: onSet,
    fit: sameSet,
    asks: ({ set, model, part }) => ({ do: "compose-set", set, change: { add: model, to: part } }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { model, part }, { twice }) => {
      await editing(page);
      await button(partOf(page, part), "Add variant").click();
      await picking(page, model);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
  },
  "remove-part": {
    does: "change",
    weight: 5,
    where: onSet,
    asks: ({ set, part }) => ({ do: "compose-set", set, change: { remove: part } }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { part }, { twice }) => {
      await editing(page);
      await button(partOf(page, part), /^Remove part: \d+$/).click();
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
  },
  "raise-part": {
    does: "change",
    weight: 5,
    where: onSet,
    asks: ({ set, part }) => ({ do: "compose-set", set, change: { raise: part } }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { part }, { twice }) => {
      await editing(page);
      await button(main(page), `Move piece up: ${part}`).click();
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
  },
  "count-part": {
    does: "change",
    weight: 5,
    where: onSet,
    fit: ({ set, part }, wanted) => (set === wanted.set && part === wanted.part ? wanted : null),
    asks: ({ set, part, quantity }) => ({
      do: "compose-set",
      set,
      change: { count: part, quantity },
    }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { part, quantity }, { twice }) => {
      await editing(page);
      await partOf(page, part)
        .getByRole("spinbutton", { name: "Units per object" })
        .fill(String(quantity));
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
  },
  "tag-set": {
    does: "change",
    weight: 4,
    where: ({ collection }) => inside(collection),
    asks: ({ set, tag }) => ({ do: "tag-set", set, tag }),
    changes: ({ set, collection }) => [inside(collection), onSet({ set })],
    prepare: async (page, { set, tag }, { twice }) => {
      const name = new RegExp(`^(?:Add tags to|Edit tags for) ${escaped(set)}$`);
      await card(page, set).hover();
      await card(page, set).getByRole("button", { name }).click();
      const dialog = page.getByRole("dialog", { name: `Edit tags — ${set}` });
      const search = dialog.getByRole("textbox", { name: "Find or create tag" });
      await search.fill(tag);
      await search.press("Enter");
      return clicking(button(dialog, "Save tags"), twice);
    },
    overtaking: described,
  },
  "star-set": {
    does: "change",
    weight: 4,
    isPersonal: true,
    canDouble: false,
    where: ({ collection }) => inside(collection),
    asks: ({ set, on }) => ({ do: "edit-set", set, to: { favorite: on } }),
    changes: ({ collection }) => [inside(collection)],
    prepare: async (page, { set, on }, { twice }) => {
      const name = on ? `Add ${set} to favorites` : `Remove ${set} from favorites`;
      return clicking(button(main(page), name), twice);
    },
  },
  "move-set": {
    does: "change",
    weight: 6,
    where: onSet,
    asks: ({ set, to }) => ({ do: "edit-set", set, to: { collection: to } }),
    changes: ({ set, from, to }) => [inside(from), inside(to), onSet({ set })],
    prepare: async (page, { to }, { twice }) => {
      await editing(page);
      await button(main(page), "Collection").click();
      const name = to === null ? "No collection" : new RegExp(`^${escaped(to)} \\(\\d+\\)$`);
      await page
        .getByRole("listbox", { name: "Collections" })
        .getByRole("option", { name, exact: true })
        .click();
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: described,
    byColleague: (desk, { set, to }) =>
      change(desk, set, { collection_id: to === null ? null : idOf(desk, "collection", to) }),
  },
  "cover-set": {
    does: "change",
    weight: 4,
    canDouble: false,
    where: onSet,
    fit: sameSet,
    asks: ({ set }) => ({ do: "edit-set", set, to: { cover: "new" } }),
    changes: (step) => [onSet(step)],
    prepare: async (page, { image: { name } }) => {
      await editing(page);
      const input = main(page).locator(IMAGES);
      return {
        control: input,
        press: () => input.setInputFiles({ name, mimeType: "image/png", buffer: contentOf(name) }),
      };
    },
    overtaking: described,
  },
  "uncover-set": {
    does: "change",
    weight: 3,
    canDouble: false,
    where: onSet,
    asks: ({ set }) => ({ do: "edit-set", set, to: { cover: null } }),
    changes: (step) => [onSet(step)],
    prepare: async (page) => {
      await editing(page);
      return clicking(button(main(page), "Remove uploaded cover"), false);
    },
    overtaking: described,
  },
  "trash-set": {
    does: "change",
    weight: 4,
    where: onSet,
    leaves: ({ collection }) => inside(collection),
    asks: ({ set }) => ({ do: "trash-set", set }),
    changes: ({ collection }) => [inside(collection)],
    prepare: async (page, _step, { twice }) => {
      await giveUpEdit(page);
      await button(main(page), "Move to Trash").click();
      const dialog = page.getByRole("dialog", { name: "Move this multipart set to Trash?" });
      return clicking(button(dialog, "Move to Trash"), twice);
    },
    byColleague: async (desk, { set }) =>
      void (await desk.call("DELETE", `multipart-models/${setIn(desk, set)}`)),
  },
  "restore-set": {
    does: "change",
    isAdministrators: true,
    weight: 6,
    where: inTrash,
    asks: ({ set }) => ({ do: "restore-set", set }),
    changes: (step, { trashedSets = [] }) => [
      inside(trashedSets.find(({ name }) => name === step.set)?.collection ?? null),
      onSet(step),
    ],
    prepare: async (page, { set }, { twice }) =>
      clicking(button(deleted(page, "multipart set", set), "Restore"), twice),
    byColleague: async (desk, { set }) =>
      void (await desk.call("POST", `multipart-models/${setIn(desk, set, true)}/restore`)),
  },
  "purge-set": {
    does: "change",
    isAdministrators: true,
    weight: 2,
    where: inTrash,
    asks: ({ set }) => ({ do: "purge-set", set }),
    changes: () => [],
    prepare: async (page, { set }, { twice }) => {
      await button(deleted(page, "multipart set", set), "Delete").click();
      return clicking(button(page, "Delete forever"), twice);
    },
  },
};
