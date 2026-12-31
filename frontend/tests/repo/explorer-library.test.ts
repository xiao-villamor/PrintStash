/**
 * What an act asks for is what the observer expects to find. An act that asked for something else
 * than its user does would blame a sound product, or let a broken one pass.
 */
import { describe, expect, it } from "vitest";
import { ACTS, type Bare } from "../e2e-real/explorer/domains";
import { titled } from "../e2e-real/explorer/library/several";
import { printing } from "../e2e-real/explorer/printing/domain";
import { intentOf } from "../e2e-real/explorer/offers";
import type { Composition } from "../e2e-real/observer/sets";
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

const picture = { name: "a.png", sha256: "picture" };
const written = (document: Extract<Intent, { do: "add-document" }>["document"]): Intent => ({
  do: "add-document",
  at: { collection: "tools" },
  document,
});
const editSet = (to: Extract<Intent, { do: "edit-set" }>["to"]): Intent => ({
  do: "edit-set",
  set: "lamp",
  to,
});
const composed = (change: Composition): Intent => ({ do: "compose-set", set: "lamp", change });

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
  {
    step: { act: "cover-model", model: "anvil", image: picture },
    asks: edit(["anvil"], { cover: "new" }),
  },
  { step: { act: "uncover-model", model: "anvil" }, asks: edit(["anvil"], { cover: null }) },
  {
    step: { act: "cover-collection", collection: "tools", image: picture },
    asks: { do: "about-collection", collection: "tools", set: { cover: "picture" } },
  },
  {
    step: { act: "uncover-collection", collection: "tools" },
    asks: { do: "about-collection", collection: "tools", set: { cover: null } },
  },
  {
    step: { act: "write-document", document: "guide", collection: "tools", text: "x" },
    asks: written({ name: "guide", holds: "text", content: "x" }),
  },
  {
    step: { act: "attach-file", document: "a", collection: "tools", file: picture },
    asks: written({ name: "a", holds: "file", content: "picture" }),
  },
  {
    step: { act: "edit-document", document: "guide", model: "anvil", text: "x" },
    asks: {
      do: "edit-document",
      at: { model: "anvil" },
      document: "guide",
      set: { content: "x" },
    },
  },
  {
    step: { act: "rename-document", document: "guide", collection: null, to: "b" },
    asks: {
      do: "edit-document",
      at: { collection: null },
      document: "guide",
      set: { name: "b" },
    },
  },
  {
    step: { act: "add-image", document: "guide", collection: null, text: "x", image: picture },
    asks: {
      do: "edit-document",
      at: { collection: null },
      document: "guide",
      set: { content: "x\n![a.png](image:picture)\n" },
    },
  },
  {
    step: { act: "trash-document", document: "guide", collection: null },
    asks: { do: "trash-document", at: { collection: null }, document: "guide" },
  },
  {
    step: { act: "restore-document", document: "guide", collection: null },
    asks: { do: "restore-document", at: { collection: null }, document: "guide" },
  },
  {
    step: { act: "purge-document", document: "guide", collection: null },
    asks: { do: "purge-document", at: { collection: null }, document: "guide" },
  },
  {
    step: { act: "new-set", set: "lamp", collection: null, description: "x", models: both },
    asks: { do: "add-set", set: "lamp", collection: null, description: "x", models: both },
  },
  { step: { act: "rename-set", set: "lamp", to: "b" }, asks: editSet({ name: "b" }) },
  { step: { act: "describe-set", set: "lamp", text: "x" }, asks: editSet({ description: "x" }) },
  {
    step: { act: "move-set", set: "lamp", from: null, to: "tools" },
    asks: editSet({ collection: "tools" }),
  },
  {
    step: { act: "star-set", set: "lamp", collection: null, on: true },
    asks: editSet({ favorite: true }),
  },
  { step: { act: "cover-set", set: "lamp", image: picture }, asks: editSet({ cover: "new" }) },
  { step: { act: "uncover-set", set: "lamp" }, asks: editSet({ cover: null }) },
  {
    step: { act: "tag-set", set: "lamp", collection: null, tag: "petg" },
    asks: { do: "tag-set", set: "lamp", tag: "petg" },
  },
  {
    step: { act: "add-part", set: "lamp", model: "anvil", part: "base" },
    asks: composed({ add: "anvil", to: null, name: "base" }),
  },
  {
    step: { act: "add-variant", set: "lamp", model: "anvil", part: "base" },
    asks: composed({ add: "anvil", to: "base" }),
  },
  { step: { act: "remove-part", set: "lamp", part: "base" }, asks: composed({ remove: "base" }) },
  { step: { act: "raise-part", set: "lamp", part: "base" }, asks: composed({ raise: "base" }) },
  {
    step: { act: "count-part", set: "lamp", part: "base", quantity: 3 },
    asks: composed({ count: "base", quantity: 3 }),
  },
  {
    step: { act: "trash-set", set: "lamp", collection: null },
    asks: { do: "trash-set", set: "lamp" },
  },
  { step: { act: "restore-set", set: "lamp" }, asks: { do: "restore-set", set: "lamp" } },
  { step: { act: "purge-set", set: "lamp" }, asks: { do: "purge-set", set: "lamp" } },
  {
    step: { act: "grant", person: "robin", collection: "tools", role: "edit", deep: true },
    asks: {
      do: "grant",
      person: "robin",
      grant: { collection: "tools", role: "edit", deep: true },
    },
  },
  {
    step: { act: "grant-all", person: "robin", role: "view" },
    asks: { do: "grant-all", person: "robin", role: "view" },
  },
  {
    step: { act: "withdraw", person: "robin", collection: "tools" },
    asks: { do: "withdraw", person: "robin", collection: "tools" },
  },
  {
    step: { act: "overstep", person: "robin", model: "anvil", tries: "delete" },
    asks: { do: "delete", models: ["anvil"] },
  },
];

describe("the acts of the Library", () => {
  it.each(ASKED)("ask for what their user does: $step.act", ({ step, asks }) => {
    expect(intentOf(step)).toEqual(asks);
  });
  it("are all named here, if they change something", () => {
    const changing = Object.entries(ACTS).filter(
      ([name, { does }]) => does === "change" && !(name in printing.acts),
    );
    expect(new Set(ASKED.map(({ step }) => step.act))).toEqual(
      new Set(changing.map(([name]) => name)),
    );
  });
});

describe("the dialog of several things", () => {
  it.each([
    { what: "Move" as const, name: "Move 2 items", other: "Move 1 item" },
    { what: "Tag" as const, name: "Tag 2 models", other: "Tag 12 models" },
    {
      what: "Delete" as const,
      name: "Delete 2 selected items?",
      other: "Delete 1 selected item?",
    },
  ])("to $what counts each of them", ({ what, name, other }) => {
    expect(titled(what, ["anvil"], ["spares"]).test(name)).toBe(true);
    expect(titled(what, ["anvil"], ["spares"]).test(other)).toBe(false);
    expect(titled(what, ["anvil"]).test(name)).toBe(false);
  });
});
