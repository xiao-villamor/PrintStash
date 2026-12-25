import type { Page } from "@playwright/test";
import type { Model, World } from "../../observer/world.ts";
import type { Press } from "../act.ts";
import { button, clicking, entering, overlay } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { contentOf } from "../files.ts";
import { escaped } from "../names.ts";
import { edit, idOf } from "./desk.ts";
import { details, openTab, pickCollection, title } from "./page.ts";
import {
  inside,
  NOUNS,
  onModel,
  TAGS,
  type LibraryPlace,
  type LibraryStep,
  type LibrarySteps,
} from "./steps.ts";

type Changes = Pick<
  LibrarySteps,
  | "upload"
  | "rename"
  | "describe"
  | "tag"
  | "untag"
  | "delete-tag"
  | "link-source"
  | "edit-details"
  | "favorite"
  | "move"
  | "delete"
>;

const GCODE = 'input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]';
const MESH = 'input[accept*=".stl"][accept*=".step"]';

/** The page that lists a Model, or listed it before it went to Trash. */
export const homeOf = (name: string, world: World): LibraryPlace =>
  inside(
    [...world.models, ...world.trash.flatMap(({ contents }) => contents ?? [])].find(
      (model: Model) => model.name === name,
    )?.collection ?? null,
  );

async function openTags(page: Page, model: string) {
  await openTab(page, "Overview");
  await button(page, new RegExp(`^(?:Add|Edit) tags (?:to|for) ${escaped(model)}$`)).click();
  const dialog = page.getByRole("dialog", { name: "Edit Model tags" });
  const saved = dialog.getByRole("status").filter({ hasText: "Saved" });
  return { dialog, after: () => saved.waitFor() };
}

/** What a colleague writes in a Model while its user edits something else in it. */
export const theirText = ({ model }: { model: string }) => ({
  act: "describe" as const,
  model,
  text: "By a colleague",
});

async function reviewed(page: Page): Promise<Press | null> {
  const review = button(details(page), "Review latest version");
  if (await review.isVisible()) await review.click();
  return null;
}

/** The acts that change one Model on its own page, and the upload that makes one. */
export const modelActs: ActsOf<Changes> = {
  upload: {
    does: "change",
    weight: 6,
    makes: true,
    where: ({ collection }) => inside(collection),
    fit: ({ collection }, wanted) => ({ ...wanted, collection }),
    asks: ({ model, collection, files }) => ({
      do: "add-model",
      details: { name: model, collection, description: "", tags: [], favorite: false },
      files,
    }),
    changes: ({ model, collection }) => [inside(collection), onModel(model)],
    simpler: (step) =>
      step.files.length > 1
        ? step.files.map((file) => ({
            ...step,
            files: step.files.filter((other) => other !== file),
          }))
        : [],
    prepare: async (page, { model, files }, { twice }) => {
      await button(page, "Upload").first().click();
      for (const { name } of files) {
        const mesh = name.endsWith(".stl");
        await page.locator(mesh ? MESH : GCODE).setInputFiles({
          name,
          mimeType: mesh ? "model/stl" : "text/plain",
          buffer: contentOf(name),
        });
      }
      await page.getByRole("dialog", { name: "Upload model" }).getByLabel("Model name").fill(model);
      return clicking(button(page, "Upload to Library"), twice);
    },
    repeat: async (page) => {
      const send = button(overlay(page), "Upload to Library");
      return (await send.isVisible()) ? clicking(send, false) : null;
    },
  },
  rename: {
    does: "change",
    weight: 7,
    where: ({ model }) => onModel(model),
    leaves: ({ to }) => onModel(to),
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model, to }) => ({ do: "edit", models: [model], set: { name: to } }),
    changes: ({ model, to }, world) => [homeOf(model, world), onModel(to)],
    renames: ({ model, to }) => ({ what: "model", from: model, to }),
    prepare: async (page, { model, to }, { twice }) => {
      await button(page, `Rename ${model}`).click();
      await title(page).fill(to);
      return entering(title(page), twice);
    },
    overtaking: theirText,
    byColleague: (desk, { model, to }) => edit(desk, model, { name: to }),
  },
  describe: {
    does: "change",
    weight: 7,
    where: ({ model }) => onModel(model),
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model, text }) => ({ do: "edit", models: [model], set: { description: text } }),
    changes: ({ model }) => [onModel(model)],
    writes: ({ model, text }) => ({ model, field: "description", values: [text] }),
    prepare: async (page, { text }, { twice }) => {
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Description" }).fill(text);
      return clicking(button(details(page), "Save changes"), twice);
    },
    repeat: reviewed,
    overtaking: ({ model }, { models }) => {
      const { tags = [] } = models.find(({ name }) => name === model) ?? {};
      return { act: "tag", model, tags, tag: "urgent" };
    },
    byColleague: (desk, { model, text }) => edit(desk, model, { description: text }),
  },
  tag: {
    does: "change",
    weight: 7,
    where: ({ model }) => onModel(model),
    fit: ({ model, tags }, wanted) =>
      model === wanted.model && !tags.includes(wanted.tag) ? { ...wanted, tags } : null,
    asks: ({ model, tags, tag }) => ({
      do: "edit",
      models: [model],
      set: { tags: [...tags, tag] },
    }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page, { model, tag }) => {
      const { dialog, after } = await openTags(page, model);
      const search = dialog.getByRole("combobox", { name: "Find or create tag" });
      await search.fill(tag);
      return { ...entering(search, false), after };
    },
    overtaking: theirText,
    byColleague: (desk, { model, tags, tag }) => edit(desk, model, { tags: [...tags, tag] }),
  },
  untag: {
    does: "change",
    weight: 5,
    canDouble: false,
    where: ({ model }) => onModel(model),
    asks: ({ model, tag }) => ({ do: "tag", models: [model], add: [], remove: [tag] }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page, { model, tag }) => {
      const { dialog, after } = await openTags(page, model);
      return { ...clicking(button(dialog, `Remove ${tag}`), false), after };
    },
    overtaking: theirText,
  },
  "delete-tag": {
    does: "change",
    isAdministrators: true,
    weight: 3,
    where: ({ model }) => onModel(model),
    asks: ({ tag }) => ({ do: "delete-tag", tag }),
    changes: (_step, { models }) => models.map(({ name }) => onModel(name)),
    prepare: async (page, { tag }, { twice }) => {
      await button(page, "Edit details").click();
      await button(details(page), `Remove ${tag}`).click();
      await details(page).getByRole("combobox", { name: "Model tags" }).fill(tag);
      await button(page, `Delete tag ${tag}`).click();
      return clicking(button(page.getByRole("dialog", { name: "Delete tag?" }), "Delete"), twice);
    },
  },
  "link-source": {
    does: "change",
    weight: 4,
    where: ({ model }) => onModel(model),
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model, url }) => ({ do: "link-source", model, source: url }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page, { url }, { twice }) => {
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Source URL" }).fill(url);
      return clicking(button(details(page), "Save changes"), twice);
    },
    repeat: reviewed,
    overtaking: theirText,
    byColleague: (desk, { model, url }) => edit(desk, model, { source_url: url }),
  },
  "edit-details": {
    does: "change",
    weight: 5,
    where: ({ model }) => onModel(model),
    leaves: ({ to }) => onModel(to),
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model, to, text }) => ({
      do: "edit",
      models: [model],
      set: { name: to, description: text },
    }),
    changes: ({ model, to }, world) => [homeOf(model, world), onModel(to)],
    renames: ({ model, to }) => ({ what: "model", from: model, to }),
    writes: ({ model, text }) => ({ model, field: "description", values: [text] }),
    prepare: async (page, { to, text }, { twice }) => {
      await button(page, "Edit details").click();
      await details(page).getByRole("textbox", { name: "Name", exact: true }).fill(to);
      await details(page).getByRole("textbox", { name: "Description" }).fill(text);
      return clicking(button(details(page), "Save changes"), twice);
    },
    repeat: reviewed,
  },
  favorite: {
    does: "change",
    weight: 6,
    isPersonal: true,
    canDouble: false,
    where: ({ model }) => onModel(model),
    asks: ({ model, on }) => ({ do: "edit", models: [model], set: { favorite: on } }),
    changes: ({ model }) => [onModel(model)],
    prepare: async (page, { model, on }, { twice }) => {
      const name = on ? `Add ${model} to favorites` : `Remove ${model} from favorites`;
      return clicking(button(page.getByRole("main"), name), twice);
    },
    overtaking: theirText,
    byColleague: async (desk, { model, on }) =>
      void (await desk.call(on ? "PUT" : "DELETE", `models/${idOf(desk, "model", model)}/star`)),
  },
  move: {
    does: "change",
    weight: 8,
    where: ({ model }) => onModel(model),
    fit: ({ model, from, to }, wanted) =>
      model === wanted.model && to === wanted.to ? { ...wanted, from } : null,
    asks: ({ model, to }) => ({ do: "edit", models: [model], set: { collection: to } }),
    changes: ({ from, to }) => [inside(from), inside(to)],
    writes: ({ model, from, to }) => ({
      model,
      field: "collection",
      values: [from ?? "", to ?? ""],
    }),
    prepare: async (page, { from, to }, { twice, again }) => {
      await button(page, "Edit details").click();
      await pickCollection(page, again ? [from, to] : [from], to);
      return clicking(button(details(page), "Save changes"), twice);
    },
    repeat: reviewed,
    overtaking: theirText,
    byColleague: (desk, { model, to }) => {
      const address = desk.stored.collections.find(({ path }) => path === to)?.address ?? "";
      return edit(desk, model, { collection: address });
    },
  },
  delete: {
    does: "change",
    weight: 3,
    where: ({ model }) => onModel(model),
    leaves: () => null,
    asks: ({ model }) => ({ do: "delete", models: [model] }),
    changes: ({ model }, world) => [homeOf(model, world), { page: "trash" }],
    prepare: async (page, _step, { twice }) => {
      await button(page, "More model actions").click();
      await page.getByRole("menuitem", { name: "Delete model", exact: true }).click();
      return clicking(button(page.getByRole("dialog"), "Delete"), twice);
    },
    byColleague: async (desk, { model }) =>
      void (await desk.call("DELETE", `models/${idOf(desk, "model", model)}`)),
  },
};

/** What can be changed in a Model. */
export function changesOfModel(world: World, name: string, serial: number): LibraryStep[] {
  const model = world.models.find((entry) => entry.name === name);
  if (!model) return [];
  const tag = TAGS.find((one) => !model.tags.includes(one));
  const targets = [null, ...world.collections].filter((path) => path !== model.collection);
  return [
    { act: "rename", model: name, to: `${NOUNS[serial % NOUNS.length]} ${serial}` },
    { act: "describe", model: name, text: `Print ${serial} of these` },
    ...(tag === undefined ? [] : [{ act: "tag" as const, model: name, tags: model.tags, tag }]),
    ...model.tags.slice(0, 1).flatMap((one) => [
      { act: "untag" as const, model: name, tag: one },
      { act: "delete-tag" as const, model: name, tag: one },
    ]),
    { act: "link-source", model: name, url: `https://example.com/models/${serial}` },
    {
      act: "edit-details",
      model: name,
      to: `${NOUNS[serial % NOUNS.length]} ${serial}`,
      text: `Changed at step ${serial}`,
    },
    { act: "favorite", model: name, on: !model.favorite },
    ...targets.map((to) => ({ act: "move" as const, model: name, from: model.collection, to })),
    { act: "delete", model: name },
  ];
}
