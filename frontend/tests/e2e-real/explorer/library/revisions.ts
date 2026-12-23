import type { Locator, Page } from "@playwright/test";
import type { Artifact, World } from "../../observer/world.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { artifact, contentOf } from "../files.ts";
import { openRevision, openTab } from "./page.ts";
import { onModel, TAGS, type LibraryStep, type LibrarySteps } from "./steps.ts";

type Changes = Pick<
  LibrarySteps,
  | "add-revision"
  | "judge-revision"
  | "recommend-revision"
  | "trash-revision"
  | "trash-file"
  | "restore-file"
  | "tag-file"
  | "label-revisions"
>;
type OfFile = { model: string; file: Artifact };

const STATUSES = [
  { status: "known_good", choice: "Known good" },
  { status: "failed", choice: "Failed" },
  { status: "needs_test", choice: "Needs test" },
];

const where = ({ model }: Pick<OfFile, "model">) => onModel(model);
const changes = ({ model }: Pick<OfFile, "model">) => [onModel(model)];
const isGcode = ({ name }: Artifact) => name.endsWith(".gcode");

const theirText = ({ model }: OfFile) => ({
  act: "describe" as const,
  model,
  text: "By a colleague",
});

const sameFile = <Step extends OfFile>(offer: Step, wanted: Step): Step | null =>
  offer.model === wanted.model && offer.file.sha256 === wanted.file.sha256 ? wanted : null;

async function editing(page: Page, { file }: OfFile): Promise<Locator> {
  await button(await openRevision(page, file.name), "Edit revision").click();
  return page.getByRole("dialog", { name: "Edit revision" });
}

/** The acts on the files of a Model: its revisions, and the source files it can put aside. */
export const revisionActs: ActsOf<Changes> = {
  "add-revision": {
    does: "change",
    weight: 6,
    where,
    fit: ({ model }, wanted) => (model === wanted.model ? wanted : null),
    asks: ({ model, file }) => ({ do: "add-file", model, file }),
    changes,
    prepare: async (page, { file }, { twice }) => {
      await openTab(page, "Print");
      await button(page.getByRole("main"), "Add revision").first().click();
      const dialog = page.getByRole("dialog", { name: "Add G-code revision" });
      await dialog.locator('input[type="file"]').setInputFiles({
        name: file.name,
        mimeType: "text/plain",
        buffer: contentOf(file.name),
      });
      return clicking(button(dialog, "Add revision"), twice);
    },
  },
  "judge-revision": {
    does: "change",
    weight: 6,
    where,
    fit: sameFile,
    asks: ({ model, file, status, notes }) => ({
      do: "mark",
      model,
      sha256: file.sha256,
      set: { status, notes },
    }),
    changes,
    prepare: async (page, step, { twice }) => {
      const dialog = await editing(page, step);
      const { choice = "Unmarked" } = STATUSES.find(({ status }) => status === step.status) ?? {};
      await dialog.getByRole("radio", { name: choice, exact: true }).click();
      await dialog.getByRole("textbox", { name: "Notes" }).fill(step.notes);
      return clicking(button(dialog, "Save Revision"), twice);
    },
    overtaking: theirText,
  },
  "recommend-revision": {
    does: "change",
    weight: 6,
    where,
    fit: sameFile,
    asks: ({ model, file }) => ({
      do: "mark",
      model,
      sha256: file.sha256,
      set: { recommended: true },
    }),
    changes,
    prepare: async (page, step, { twice }) => {
      const dialog = await editing(page, step);
      await dialog.getByRole("radio", { name: "Make this Revision recommended" }).click();
      return clicking(button(dialog, "Save Revision"), twice);
    },
    overtaking: theirText,
  },
  "trash-revision": {
    does: "change",
    weight: 4,
    where,
    fit: sameFile,
    asks: ({ model, file }) => ({ do: "remove-file", model, sha256: file.sha256 }),
    changes,
    prepare: async (page, { file }, { twice }) => {
      const open = await openRevision(page, file.name);
      await button(open, /^More actions for /).click();
      await page.getByRole("menuitem", { name: "Move to trash" }).click();
      return clicking(button(page.getByRole("dialog"), /^(?:Move to trash|Delete)/), twice);
    },
  },
  "trash-file": {
    does: "change",
    weight: 5,
    where,
    fit: sameFile,
    asks: ({ model, file }) => ({ do: "trash-file", model, sha256: file.sha256 }),
    changes,
    prepare: async (page, { file }, { twice }) => {
      await openTab(page, "Files");
      await button(page, `Actions for ${file.name}`).click();
      await page.getByRole("menuitem", { name: "Move to trash" }).click();
      return clicking(button(page.getByRole("dialog"), "Move to trash"), twice);
    },
  },
  "restore-file": {
    does: "change",
    weight: 7,
    where,
    fit: sameFile,
    asks: ({ model, file }) => ({ do: "restore-file", model, sha256: file.sha256 }),
    changes,
    prepare: async (page, _step, { twice }) => {
      await openTab(page, "Files");
      return clicking(button(page.getByRole("tabpanel"), "Restore").first(), twice);
    },
  },
  "tag-file": {
    does: "change",
    weight: 5,
    where,
    fit: (offer, wanted) => (offer.tag === wanted.tag ? sameFile(offer, wanted) : null),
    asks: ({ model, file, tag }) => ({
      do: "mark",
      model,
      sha256: file.sha256,
      set: { tags: [tag] },
    }),
    changes,
    prepare: async (page, { file, tag }, { twice }) => {
      if (isGcode(file))
        await button(await openRevision(page, file.name), /^More actions for /).click();
      else {
        await openTab(page, "Files");
        await button(page, `Actions for ${file.name}`).click();
      }
      await page.getByRole("menuitem", { name: /^(?:Add|Edit) tags$/ }).click();
      const dialog = page.getByRole("dialog", { name: `Edit tags — ${file.name}` });
      const search = dialog.getByRole("textbox", { name: "Find or create tag" });
      await search.fill(tag);
      await button(dialog, tag).or(button(dialog, "Create tag")).first().click();
      return clicking(button(dialog, "Save tags"), twice);
    },
    overtaking: theirText,
  },
  "label-revisions": {
    does: "change",
    weight: 5,
    where,
    fit: ({ model, files }, wanted) =>
      model === wanted.model && files.length > 1 ? { ...wanted, files } : null,
    asks: ({ model, files, label }) => ({
      do: "all",
      parts: files.map(({ sha256 }) => ({ do: "mark", model, sha256, set: { label } })),
    }),
    changes,
    prepare: async (page, { files, label }, { twice }) => {
      await button(await openRevision(page, files[0].name), /^More actions for /).click();
      await page.getByRole("menuitem", { name: "Edit labels" }).click();
      const boxes = page.getByRole("checkbox", { name: /^Select revision / });
      await boxes.first().waitFor();
      for (const box of await boxes.all()) await box.check();
      await page.getByPlaceholder("Label (blank clears)").fill(label);
      return clicking(button(page, "Apply label"), twice);
    },
  },
};

/** What can be done to the files of a Model. */
export function changesOfFiles(world: World, name: string, serial: number): LibraryStep[] {
  const model = world.models.find((entry) => entry.name === name);
  if (!model) return [];
  const alone = model.files.filter(
    (file) => model.files.filter((other) => other.name === file.name).length === 1,
  );
  const gcodes = model.files.filter(isGcode);
  const revisions = alone.filter(isGcode).slice(0, 2);
  const untagged = alone
    .filter(({ sha256 }) =>
      model.kept?.marks.some((one) => one.sha256 === sha256 && !one.tags.length),
    )
    .slice(0, 2);
  const { status } = STATUSES[serial % STATUSES.length];
  const isRecommended = ({ sha256 }: Artifact) =>
    model.kept?.marks.some((one) => one.sha256 === sha256 && one.recommended);
  const trashed = (model.kept?.trashedFiles ?? []).flatMap(({ name: file, sha256 }) =>
    sha256 === null ? [] : [{ name: file, sha256 }],
  );
  return [
    { act: "add-revision", model: name, file: artifact(`slice ${serial}.gcode`) },
    ...revisions.map((file) => ({
      act: "judge-revision" as const,
      model: name,
      file,
      status,
      notes: `Seen at step ${serial}`,
    })),
    ...revisions
      .filter((file) => !isRecommended(file))
      .map((file) => ({ act: "recommend-revision" as const, model: name, file })),
    ...untagged.map((file) => ({
      act: "tag-file" as const,
      model: name,
      file,
      tag: TAGS[serial % TAGS.length],
    })),
    ...(gcodes.length > 1 && gcodes.every((file) => alone.includes(file))
      ? [{ act: "label-revisions" as const, model: name, files: gcodes, label: `cut ${serial}` }]
      : []),
    ...(model.files.length > 1
      ? revisions.map((file) => ({ act: "trash-revision" as const, model: name, file }))
      : []),
    ...(model.files.some(isGcode)
      ? alone
          .filter((file) => !isGcode(file))
          .slice(0, 1)
          .map((file) => ({ act: "trash-file" as const, model: name, file }))
      : []),
    ...(trashed.length === 1
      ? trashed.map((file) => ({ act: "restore-file" as const, model: name, file }))
      : []),
  ];
}
