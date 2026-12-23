/**
 * What an act asks for is what the observer expects to find. An act that asked for something else
 * than its user does would blame a sound product, or let a broken one pass.
 */
import { describe, expect, it } from "vitest";
import type { Bare } from "../e2e-real/explorer/domains";
import { library } from "../e2e-real/explorer/library/domain";
import { intentOf } from "../e2e-real/explorer/offers";
import type { Intent } from "../e2e-real/observer/world";

const cut = { name: "cut.gcode", sha256: "cut" };
const mesh = { name: "mesh.stl", sha256: "mesh" };
const both = ["anvil", "clamp"];
const tag = (models: string[], add: string[], remove: string[]): Intent => ({
  do: "tag",
  models,
  add,
  remove,
});
const edit = (models: string[], set: Extract<Intent, { do: "edit" }>["set"]): Intent => ({
  do: "edit",
  models,
  set,
});
const mark = (sha256: string, set: Extract<Intent, { do: "mark" }>["set"]): Intent => ({
  do: "mark",
  model: "anvil",
  sha256,
  set,
});
const all = (...parts: Intent[]): Intent => ({ do: "all", parts });
const inTurn = (what: "restore" | "purge"): Intent[] =>
  both.map((name) => ({ do: what, models: [name] }));

const ASKED: { step: Bare; asks: Intent }[] = [
  {
    step: { act: "upload", model: "anvil", collection: "tools", files: [cut] },
    asks: {
      do: "add-model",
      details: { name: "anvil", collection: "tools", description: "", tags: [], favorite: false },
      files: [cut],
    },
  },
  { step: { act: "rename", model: "anvil", to: "b" }, asks: edit(["anvil"], { name: "b" }) },
  {
    step: { act: "describe", model: "anvil", text: "x" },
    asks: edit(["anvil"], { description: "x" }),
  },
  {
    step: { act: "edit-details", model: "anvil", to: "b", text: "x" },
    asks: edit(["anvil"], { name: "b", description: "x" }),
  },
  {
    step: { act: "tag", model: "anvil", tags: ["petg"], tag: "draft" },
    asks: edit(["anvil"], { tags: ["petg", "draft"] }),
  },
  { step: { act: "untag", model: "anvil", tag: "petg" }, asks: tag(["anvil"], [], ["petg"]) },
  {
    step: { act: "delete-tag", model: "anvil", tag: "petg" },
    asks: { do: "delete-tag", tag: "petg" },
  },
  {
    step: { act: "link-source", model: "anvil", url: "https://example.com/" },
    asks: { do: "link-source", model: "anvil", source: "https://example.com/" },
  },
  {
    step: { act: "favorite", model: "anvil", on: true },
    asks: edit(["anvil"], { favorite: true }),
  },
  {
    step: { act: "move", model: "anvil", from: null, to: "tools" },
    asks: edit(["anvil"], { collection: "tools" }),
  },
  { step: { act: "delete", model: "anvil" }, asks: { do: "delete", models: ["anvil"] } },
  { step: { act: "restore", model: "anvil" }, asks: { do: "restore", models: ["anvil"] } },
  { step: { act: "purge", model: "anvil" }, asks: { do: "purge", models: ["anvil"] } },
  {
    step: { act: "add-revision", model: "anvil", file: cut },
    asks: { do: "add-file", model: "anvil", file: cut },
  },
  {
    step: { act: "judge-revision", model: "anvil", file: cut, status: "failed", notes: "x" },
    asks: mark("cut", { status: "failed", notes: "x" }),
  },
  {
    step: { act: "recommend-revision", model: "anvil", file: cut },
    asks: mark("cut", { recommended: true }),
  },
  {
    step: { act: "tag-file", model: "anvil", file: mesh, tag: "petg" },
    asks: mark("mesh", { tags: ["petg"] }),
  },
  {
    step: { act: "label-revisions", model: "anvil", files: [cut, mesh], label: "cut 1" },
    asks: { do: "label-files", model: "anvil", files: ["cut", "mesh"], label: "cut 1" },
  },
  {
    step: { act: "trash-revision", model: "anvil", file: cut },
    asks: { do: "remove-file", model: "anvil", sha256: "cut" },
  },
  {
    step: { act: "trash-file", model: "anvil", file: mesh },
    asks: { do: "trash-file", model: "anvil", sha256: "mesh" },
  },
  {
    step: { act: "restore-file", model: "anvil", file: mesh },
    asks: { do: "restore-file", model: "anvil", sha256: "mesh" },
  },
  {
    step: { act: "create-collection", collection: "tools", taken: false },
    asks: { do: "create-collection", collection: "tools" },
  },
  {
    step: { act: "rename-collection", collection: "tools", to: "b" },
    asks: { do: "rename-collection", collection: "tools", to: "b" },
  },
  {
    step: { act: "describe-collection", collection: "tools", text: "x" },
    asks: { do: "about-collection", collection: "tools", set: { description: "x" } },
  },
  {
    step: { act: "tag-collection", collection: "tools", tags: ["petg"], tag: "draft", on: true },
    asks: { do: "about-collection", collection: "tools", set: { tags: ["petg", "draft"] } },
  },
  {
    step: { act: "tag-collection", collection: "tools", tags: ["petg"], tag: "petg", on: false },
    asks: { do: "about-collection", collection: "tools", set: { tags: [] } },
  },
  {
    step: { act: "delete-collection", collection: "tools" },
    asks: { do: "delete-collection", collection: "tools" },
  },
  {
    step: { act: "restore-collection", collection: "tools" },
    asks: { do: "restore-collection", collection: "tools" },
  },
  {
    step: { act: "purge-collection", collection: "tools" },
    asks: { do: "purge-collection", collection: "tools" },
  },
  {
    step: { act: "move-several", models: both, collections: ["a/b"], from: "a", to: null },
    asks: all(edit(both, { collection: null }), {
      do: "move-collection",
      collection: "a/b",
      to: null,
    }),
  },
  {
    step: { act: "undo-move", models: both, from: "tools", to: null },
    asks: all(edit(both, { collection: null }), edit(both, { collection: "tools" })),
  },
  {
    step: { act: "tag-several", models: both, from: null, tag: "petg" },
    asks: tag(both, ["petg"], []),
  },
  {
    step: { act: "undo-tag", models: both, from: null, tag: "petg" },
    asks: all(tag(both, ["petg"], []), tag(["anvil"], [], ["petg"]), tag(["clamp"], [], ["petg"])),
  },
  {
    step: { act: "delete-several", models: both, collections: ["tools"], from: null },
    asks: all({ do: "delete", models: both }, { do: "delete-collection", collection: "tools" }),
  },
  {
    step: { act: "undo-delete", models: both, from: null },
    asks: all({ do: "delete", models: both }, ...inTurn("restore")),
  },
  { step: { act: "restore-several", models: both }, asks: all(...inTurn("restore")) },
  { step: { act: "purge-several", models: both }, asks: all(...inTurn("purge")) },
  { step: { act: "save-view", view: "a" }, asks: { do: "save-view", view: "a" } },
  {
    step: { act: "rename-view", view: "a", to: "b" },
    asks: { do: "rename-view", view: "a", to: "b" },
  },
  { step: { act: "delete-view", view: "a" }, asks: { do: "delete-view", view: "a" } },
];

describe("the acts of the Library", () => {
  it.each(ASKED)("ask for what their user does: $step.act", ({ step, asks }) => {
    expect(intentOf(step)).toEqual(asks);
  });
  it("are all named here, if they change something", () => {
    const changing = Object.entries(library.acts).filter(([, { does }]) => does === "change");
    expect(new Set(ASKED.map(({ step }) => step.act))).toEqual(
      new Set(changing.map(([name]) => name)),
    );
  });
});
