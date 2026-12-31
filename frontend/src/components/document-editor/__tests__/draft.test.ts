/**
 * Two people can change one Document at once. These rules decide what a save sends and
 * what it carries over, so a changed title never takes someone else's paragraph away.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  changedFields,
  combineDraft,
  draftChanges,
  startedFrom,
  yieldDraft,
  type DocumentFields,
} from "@/components/document-editor/draft";

const BASE: DocumentFields = { name: "Setup", body: "First", model_visibility: "direct" };

describe("changedFields", () => {
  it.each([
    { label: "nothing", draft: {}, expected: [] },
    { label: "the name", draft: { name: "Setup 2" }, expected: ["name"] },
    { label: "a cleared body", draft: { body: "" }, expected: ["body"] },
    {
      label: "the visibility",
      draft: { model_visibility: "subtree" as const },
      expected: ["model_visibility"],
    },
    { label: "a blank name as unchanged", draft: { name: "  " }, expected: [] },
    { label: "spaces around the name as unchanged", draft: { name: " Setup " }, expected: [] },
  ])("reports $label", ({ draft, expected }) => {
    expect(changedFields(BASE, { ...BASE, ...draft })).toEqual(expected);
  });
});

describe("startedFrom", () => {
  const EPOCH = "a".repeat(32);
  const saved = { ...BASE, edit_epoch: EPOCH, edit_version: 2 };

  it.each([
    { label: "the version still saved", change: {}, expected: true },
    { label: "an earlier version", change: { edit_version: 1, body: "Older" }, expected: true },
    { label: "a version not reached yet", change: { edit_version: 3 }, expected: false },
    { label: "another name at one version", change: { name: "Other" }, expected: false },
    { label: "other words at one version", change: { body: "Other" }, expected: false },
    {
      label: "a library since restored",
      change: { edit_epoch: "b".repeat(32), edit_version: 9 },
      expected: true,
    },
  ])("answers $expected for $label", ({ change, expected }) => {
    expect(startedFrom({ ...saved, ...change }, saved)).toBe(expected);
  });

  it("accepts the draft of a guide that was never saved", () => {
    const unsaved = { ...BASE, edit_epoch: null, edit_version: null };

    expect(startedFrom(unsaved, unsaved)).toBe(true);
  });
});

describe("draftChanges", () => {
  it("sends only the field that the draft changed", () => {
    expect(draftChanges(BASE, { ...BASE, name: " Setup 2 " })).toEqual({ name: "Setup 2" });
  });
});

describe("combineDraft", () => {
  it("keeps independent changes from both sides", () => {
    const combined = combineDraft(
      BASE,
      { ...BASE, name: "Setup 2" },
      { ...BASE, body: "First\n\nSecond", model_visibility: "subtree" },
    );

    expect(combined).toEqual({
      fields: { name: "Setup 2", body: "First\n\nSecond", model_visibility: "subtree" },
      conflicts: [],
    });
  });

  it("reports the field that both sides changed", () => {
    const combined = combineDraft(BASE, { ...BASE, body: "Mine" }, { ...BASE, body: "Theirs" });

    expect(combined).toEqual({ fields: { ...BASE, body: "Mine" }, conflicts: ["body"] });
  });

  it("finds no conflict in the same change made twice", () => {
    const same = { ...BASE, body: "Same" };

    expect(combineDraft(BASE, same, same)).toEqual({ fields: same, conflicts: [] });
  });

  it("drops a visibility that the Document no longer has", () => {
    const combined = combineDraft(
      BASE,
      { ...BASE, model_visibility: "subtree" },
      { ...BASE, model_visibility: null },
    );

    expect(combined).toEqual({ fields: { ...BASE, model_visibility: null }, conflicts: [] });
  });
});

describe("yieldDraft", () => {
  it("gives up only the field in conflict", () => {
    const mine = { ...BASE, name: "Setup 2", body: "Mine" };

    expect(yieldDraft(BASE, mine, { ...BASE, body: "Theirs" })).toEqual({
      ...BASE,
      name: "Setup 2",
      body: "Theirs",
    });
  });

  it("takes everything saved when nothing is in conflict", () => {
    const saved = { ...BASE, body: "Theirs" };

    expect(yieldDraft(BASE, { ...BASE, name: "Setup 2" }, saved)).toEqual(saved);
  });
});
