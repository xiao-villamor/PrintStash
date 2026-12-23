import type { Page } from "@playwright/test";
import { setTimeout as pause } from "node:timers/promises";
import type { Doc, Shelf, World } from "../../observer/world.ts";
import type { Desk, Press } from "../act.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf, Place } from "../domains.ts";
import { contentOf } from "../files.ts";
import { idOf } from "../library/desk.ts";
import { openTab } from "../library/page.ts";
import { inside, onModel } from "../library/steps.ts";
import { escaped } from "../names.ts";
import type { DocumentPlace, DocumentSteps } from "./steps.ts";

const IMAGE_MS = 10_000;
const POLL_MS = 50;
const CONTRACT = { "X-PrintStash-Edit-Contract": "conditional-v1" };

/** Where the documents of a shelf are listed. */
const listOf = (shelf: Shelf): Place =>
  "model" in shelf ? onModel(shelf.model) : { page: "documents", collection: shelf.collection };
const onDocument = ({ document }: { document: string }): DocumentPlace => ({
  page: "document",
  document,
});

/** What a shelf is called in a step of the observer. */
export const shelfOf = (step: Shelf): Shelf =>
  "model" in step ? { model: step.model } : { collection: step.collection };

/** What a file becomes as a document. The text of one that can be written in is kept as text. */
function writtenFrom(document: string, { name, sha256 }: { name: string; sha256: string }) {
  if (name.endsWith(".txt"))
    return { name: document, holds: "text" as const, content: contentOf(name).toString() };
  return { name: document, holds: "file" as const, content: sha256 };
}

async function choosing(page: Page, shelf: Shelf, choice: "file" | "text") {
  const main = page.getByRole("main");
  if (!("model" in shelf)) return button(main, choice === "file" ? "Upload file" : "New document");
  await openTab(page, "Documentation");
  await button(main, "Add attachment").click();
  const name = choice === "file" ? "Attach file" : "New document";
  return page.getByRole("menuitem", { name, exact: true });
}

const nameField = (page: Page) => page.getByRole("textbox", { name: "Document name" });
const textField = (page: Page) => page.getByRole("textbox", { name: "Markdown source" });

/** Opens the editor on what is stored. Whoever has an edit that was not saved gives it up. */
async function editing(page: Page) {
  const isOpen = await nameField(page).isVisible();
  if (isOpen && !(await nameField(page).isEditable())) await page.reload();
  await nameField(page)
    .or(page.getByRole("main").getByRole("tab", { name: "Edit", exact: true }))
    .first()
    .waitFor();
  if (!(await nameField(page).isVisible()))
    await page.getByRole("main").getByRole("tab", { name: "Edit", exact: true }).click();
  await nameField(page).waitFor();
}

const saving = (page: Page, twice: boolean): Press =>
  clicking(button(page.getByRole("main"), "Save"), twice);

async function savingAgain(page: Page): Promise<Press | null> {
  const main = page.getByRole("main");
  const review = button(main, "Use latest version as edit base");
  if (await review.isVisible()) await review.click();
  const save = button(main, "Save");
  return (await save.isVisible()) ? clicking(save, false) : null;
}

/** The identity of a document that the colleague knows by its name. */
export function documentIn(
  { stored }: Desk,
  step: { document: string } & Shelf,
  trashed = false,
): number {
  const model = "model" in step ? stored.models.find(({ name }) => name === step.model) : null;
  const all = (trashed ? stored.documentTrash : stored.documents) ?? [];
  const found = all.find(
    (one) =>
      one.name === step.document &&
      ("model" in step ? one.model === model?.id : one.collection === step.collection),
  );
  if (!found) throw new Error(`The colleague finds no document ${step.document}`);
  return found.id;
}

async function change(
  desk: Desk,
  step: { document: string } & Shelf,
  set: { name?: string; body?: string },
): Promise<void> {
  const path = `documents/${documentIn(desk, step)}`;
  const tag = (await desk.call("GET", path)).headers.get("ETag") ?? "";
  await desk.call("PUT", path, JSON.stringify(set), { "If-Match": tag, ...CONTRACT });
}

const listed = (step: { document: string } & Shelf) => [listOf(step), onDocument(step)];

/** What an image of the user is called in a text, as the observer reads it. */
export const withImage = (text: string, { name, sha256 }: { name: string; sha256: string }) =>
  `${text}\n![${name}](image:${sha256})\n`;

/** The acts on documents, of a collection or of a Model. */
export const documentActs: ActsOf<DocumentSteps> = {
  "open-documents": {
    does: "look",
    weight: 5,
    where: ({ collection }) => inside(collection),
    leadsTo: ({ collection }) => ({ page: "documents", collection }),
    look: async (page) => {
      await button(page.getByRole("main"), "More").click();
      await page.getByRole("menuitem", { name: "Documents", exact: true }).click();
    },
  },
  "show-models": {
    does: "look",
    weight: 2,
    where: ({ collection }) => ({ page: "documents", collection }),
    leadsTo: ({ collection }) => inside(collection),
    look: (page) => button(page.getByRole("main"), "Models").click(),
  },
  "open-attachments": {
    does: "look",
    weight: 4,
    where: ({ model }) => onModel(model),
    look: (page) => openTab(page, "Documentation"),
  },
  "open-document": {
    does: "look",
    weight: 6,
    where: listOf,
    leadsTo: onDocument,
    look: async (page, step) => {
      const main = page.getByRole("main");
      if ("model" in step) await openTab(page, "Documentation");
      const entry = new RegExp(`^${escaped(step.document)} .* · `);
      await main.getByRole("link", { name: entry }).click();
      if ("model" in step) await page.getByRole("link", { name: "Edit", exact: true }).click();
    },
  },
  "write-document": {
    does: "change",
    weight: 7,
    makes: true,
    where: listOf,
    leaves: onDocument,
    fit: (offer, wanted) =>
      JSON.stringify(shelfOf(offer)) === JSON.stringify(shelfOf(wanted)) ? wanted : null,
    asks: ({ document, text, ...shelf }) => ({
      do: "add-document",
      at: shelfOf(shelf),
      document: { name: document, holds: "text", content: text },
    }),
    changes: listed,
    prepare: async (page, { document, text, ...shelf }, { twice }) => {
      await (await choosing(page, shelf, "text")).click();
      await nameField(page).fill(document);
      await textField(page).fill(text);
      return saving(page, twice);
    },
    repeat: savingAgain,
    byColleague: async (desk, { document, text, ...shelf }) => {
      const place =
        "model" in shelf
          ? { model_id: idOf(desk, "model", shelf.model) }
          : {
              collection_id:
                shelf.collection === null ? null : idOf(desk, "collection", shelf.collection),
            };
      const body = JSON.stringify({ name: document, body: text, ...place });
      await desk.call("POST", "documents", body);
    },
  },
  "attach-file": {
    does: "change",
    weight: 6,
    makes: true,
    canDouble: false,
    where: listOf,
    leaves: (step) => ("model" in step ? onModel(step.model) : onDocument(step)),
    fit: (offer, wanted) =>
      JSON.stringify(shelfOf(offer)) === JSON.stringify(shelfOf(wanted)) ? wanted : null,
    asks: ({ document, file, ...shelf }) => ({
      do: "add-document",
      at: shelfOf(shelf),
      document: writtenFrom(document, file),
    }),
    changes: listed,
    prepare: async (page, { file, ...shelf }) => {
      const control = await choosing(page, shelf, "file");
      const [chooser] = await Promise.all([page.waitForEvent("filechooser"), control.click()]);
      const bytes = { mimeType: "application/octet-stream", buffer: contentOf(file.name) };
      return { press: () => chooser.setFiles({ name: file.name, ...bytes }) };
    },
  },
  "edit-document": {
    does: "change",
    weight: 8,
    where: onDocument,
    fit: ({ document }, wanted) => (document === wanted.document ? wanted : null),
    asks: ({ document, text, ...shelf }) => ({
      do: "edit-document",
      at: shelfOf(shelf),
      document,
      set: { content: text },
    }),
    changes: listed,
    prepare: async (page, { text }, { twice }) => {
      await editing(page);
      await textField(page).fill(text);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: ({ text: _text, ...step }) => ({
      ...step,
      act: "rename-document",
      to: `${step.document} by a colleague`,
    }),
    byColleague: (desk, step) => change(desk, step, { body: step.text }),
  },
  "rename-document": {
    does: "change",
    weight: 6,
    where: onDocument,
    leaves: ({ to }) => onDocument({ document: to }),
    fit: ({ document }, wanted) => (document === wanted.document ? wanted : null),
    asks: ({ document, to, ...shelf }) => ({
      do: "edit-document",
      at: shelfOf(shelf),
      document,
      set: { name: to },
    }),
    changes: (step) => [listOf(step), onDocument({ document: step.to })],
    renames: ({ document, to }) => ({ what: "document", from: document, to }),
    prepare: async (page, { to }, { twice }) => {
      await editing(page);
      await nameField(page).fill(to);
      return saving(page, twice);
    },
    repeat: savingAgain,
    overtaking: ({ to: _to, ...step }) => ({
      ...step,
      act: "edit-document",
      text: "By a colleague",
    }),
    byColleague: (desk, step) => change(desk, step, { name: step.to }),
  },
  "add-image": {
    does: "change",
    weight: 5,
    where: onDocument,
    fit: ({ document, text }, wanted) =>
      document === wanted.document ? { ...wanted, text } : null,
    asks: ({ document, text, image, ...shelf }) => ({
      do: "edit-document",
      at: shelfOf(shelf),
      document,
      set: { content: withImage(text, image) },
    }),
    changes: listed,
    prepare: async (page, { image }, { twice }) => {
      await editing(page);
      const text = textField(page);
      const before = await text.inputValue();
      await text.press("Control+End");
      await text.evaluate(
        (field, { name, bytes }) => {
          const clipboardData = new DataTransfer();
          clipboardData.items.add(new File([new Uint8Array(bytes)], name, { type: "image/png" }));
          field.dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true }));
        },
        { name: image.name, bytes: [...contentOf(image.name)] },
      );
      const deadline = performance.now() + IMAGE_MS;
      while ((await text.inputValue()) === before) {
        if (performance.now() > deadline) throw new Error("The page took no image");
        await pause(POLL_MS);
      }
      return saving(page, twice);
    },
  },
  "trash-document": {
    does: "change",
    weight: 4,
    where: listOf,
    asks: ({ document, ...shelf }) => ({ do: "trash-document", at: shelfOf(shelf), document }),
    changes: (step) => [listOf(step)],
    prepare: async (page, step, { twice }) => {
      const main = page.getByRole("main");
      if ("model" in step) {
        await openTab(page, "Documentation");
        await button(main, `Delete ${step.document}`).click();
      } else {
        const entry = page.getByRole("link", {
          name: new RegExp(`^${escaped(step.document)} .* · `),
        });
        await entry.locator("..").getByRole("button", { name: "Delete document" }).click();
      }
      return clicking(
        button(page.getByRole("dialog", { name: "Delete document?" }), "Delete"),
        twice,
      );
    },
    byColleague: async (desk, step) =>
      void (await desk.call("DELETE", `documents/${documentIn(desk, step)}`)),
  },
  "restore-document": {
    does: "change",
    weight: 1,
    isTheirsAlone: true,
    asks: ({ document, ...shelf }) => ({ do: "restore-document", at: shelfOf(shelf), document }),
    changes: listed,
    prepare: () => Promise.reject(new Error("No page lists the deleted documents")),
    byColleague: async (desk, step) =>
      void (await desk.call("POST", `documents/${documentIn(desk, step, true)}/restore`)),
  },
  "purge-document": {
    does: "change",
    weight: 1,
    isTheirsAlone: true,
    asks: ({ document, ...shelf }) => ({ do: "purge-document", at: shelfOf(shelf), document }),
    changes: () => [],
    prepare: () => Promise.reject(new Error("No page lists the deleted documents")),
    byColleague: async (desk, step) =>
      void (await desk.call("DELETE", `documents/${documentIn(desk, step, true)}/permanent`)),
  },
};

type Held = { shelf: Shelf; kept: Doc[]; trashed: Doc[] };

/** Where the documents are that somebody knows of, and what is in Trash of each place. */
export const shelvesIn = ({
  documents = [],
  trashedDocuments = [],
  collections,
  models,
}: World): Held[] => [
  ...[null, ...collections].map((collection) => ({
    shelf: { collection },
    kept: documents.filter((one) => one.collection === collection),
    trashed: trashedDocuments.filter((one) => one.collection === collection),
  })),
  ...models
    .filter(({ name }) => models.filter((one) => one.name === name).length === 1)
    .map(({ name, papers }) => ({
      shelf: { model: name },
      kept: papers?.kept ?? [],
      trashed: papers?.trashed ?? [],
    })),
];
