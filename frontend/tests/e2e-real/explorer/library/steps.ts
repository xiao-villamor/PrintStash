import type { Artifact } from "../../observer/world.ts";
import type { Plain, StepOf } from "../act.ts";

/** What a step in the Library, on the page of a Model or in Trash holds, for each act. */
export type LibrarySteps = {
  "open-library": Plain;
  "open-collection": { collection: string };
  "open-model": { model: string };
  "open-trash": Plain;
  search: { text: string };
  find: { text: string };
  "filter-favorites": Plain;
  "clear-filters": Plain;
  "abandon-edit": { model: string };
  "create-collection": { collection: string; taken: boolean };
  "rename-collection": { collection: string; to: string };
  "delete-collection": { collection: string };
  "restore-collection": { collection: string };
  "purge-collection": { collection: string };
  upload: { model: string; collection: string | null; files: Artifact[] };
  rename: { model: string; to: string };
  describe: { model: string; text: string };
  tag: { model: string; tags: string[]; tag: string };
  favorite: { model: string; on: boolean };
  move: { model: string; from: string | null; to: string | null };
  delete: { model: string };
  restore: { model: string };
  purge: { model: string };
  "describe-collection": { collection: string; text: string };
  "tag-collection": { collection: string; tags: string[]; tag: string; on: boolean };
  "move-several": { models: string[]; collections: string[]; from: Collection; to: Collection };
  "undo-move": { models: string[]; from: Collection; to: Collection };
  "tag-several": { models: string[]; from: Collection; tag: string };
  "undo-tag": { models: string[]; from: Collection; tag: string };
  "delete-several": { models: string[]; collections: string[]; from: Collection };
  "undo-delete": { models: string[]; from: Collection };
  "restore-several": { models: string[] };
  "purge-several": { models: string[] };
  untag: { model: string; tag: string };
  "link-source": { model: string; url: string };
  "edit-details": { model: string; to: string; text: string };
  "add-revision": { model: string; file: Artifact };
  "judge-revision": { model: string; file: Artifact; status: string; notes: string };
  "recommend-revision": { model: string; file: Artifact };
  "trash-revision": { model: string; file: Artifact };
  "trash-file": { model: string; file: Artifact };
  "restore-file": { model: string; file: Artifact };
  "tag-file": { model: string; file: Artifact; tag: string };
  "label-revisions": { model: string; files: Artifact[]; label: string };
  "delete-tag": { model: string; tag: string };
  "cover-model": { model: string; image: Artifact };
  "uncover-model": { model: string };
  "cover-collection": { collection: string; image: Artifact };
  "uncover-collection": { collection: string };
  "save-view": { view: string };
  "rename-view": { view: string; to: string };
  "delete-view": { view: string };
};

type Collection = string | null;

export type LibraryStep = StepOf<LibrarySteps>;

export type LibraryPlace =
  | { page: "library"; collection: string | null; filtered: boolean }
  | { page: "model"; model: string }
  | { page: "trash" };

/** The Library with a collection open, or at its root. */
export const inside = (collection: string | null): LibraryPlace => ({
  page: "library",
  collection: collection || null,
  filtered: false,
});

export const onModel = (model: string): LibraryPlace => ({ page: "model", model });

/** The names that new things get in turn. */
export const NOUNS = ["hinge", "Bracket mk", "gear, small", "lid (left)", "Soporte ñ"];

/** The tags that things get. */
export const TAGS = ["petg", "spare", "draft"];

export const isTop = (path: string) => !path.includes("/");

/** Whether a collection is directly in another, or at the root. */
export const childOf = (path: string, parent: string | null) =>
  parent === null
    ? isTop(path)
    : path.startsWith(`${parent}/`) && isTop(path.slice(parent.length + 1));
