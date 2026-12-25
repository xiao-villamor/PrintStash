/**
 * The first guess of the reducer decides how long a reduction takes. It must be a journey that a
 * person could do from the Library, and must keep everything that was done to the thing at stake.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Step } from "../e2e-real/explorer/domains";
import { direct } from "../e2e-real/explorer/direct";

const library: Step = { act: "open-library" };
const trash: Step = { act: "open-trash" };
const reload: Step = { act: "reload" };
const open = (model: string): Step => ({ act: "open-model", model });
const enter = (collection: string): Step => ({ act: "open-collection", collection });
const note = (model: string): Step => ({ act: "describe", model, text: `About ${model}` });
const add = (model: string, collection: string | null = null): Step => ({
  act: "upload",
  model,
  collection,
  files: [],
});

describe("direct", () => {
  it.each<{ name: string; steps: Step[]; journeys: Step[][] }>([
    {
      name: "one Model",
      steps: [open("wedge"), note("wedge"), library, open("anvil"), reload, note("anvil")],
      journeys: [[open("anvil"), note("anvil")]],
    },
    {
      name: "a Model in a collection",
      steps: [trash, library, enter("tools"), open("clamp"), note("clamp")],
      journeys: [[enter("tools"), open("clamp"), note("clamp")]],
    },
    {
      name: "a Model that was uploaded before",
      steps: [add("lid 1"), trash, library, open("lid 1"), note("lid 1")],
      journeys: [[add("lid 1"), open("lid 1"), note("lid 1")]],
    },
    {
      name: "a renamed Model that stays open",
      steps: [open("anvil"), { act: "rename", model: "anvil", to: "lid 2" }, reload, note("lid 2")],
      journeys: [[open("anvil"), { act: "rename", model: "anvil", to: "lid 2" }, note("lid 2")]],
    },
    {
      name: "what comes back from Trash",
      steps: [
        add("lid 1"),
        { act: "delete-collection", collection: "tools" },
        library,
        trash,
        { act: "restore-collection", collection: "tools" },
      ],
      journeys: [
        [
          { act: "delete-collection", collection: "tools" },
          trash,
          { act: "restore-collection", collection: "tools" },
        ],
      ],
    },
    {
      name: "a collection that is deleted while it is open",
      steps: [trash, library, enter("tools"), { act: "delete-collection", collection: "tools" }],
      journeys: [[enter("tools"), { act: "delete-collection", collection: "tools" }]],
    },
    {
      name: "a collection inside another",
      steps: [
        enter("tools"),
        enter("tools/small"),
        { act: "rename-collection", collection: "tools/small", to: "shelf 3" },
      ],
      journeys: [
        [
          enter("tools"),
          enter("tools/small"),
          { act: "rename-collection", collection: "tools/small", to: "shelf 3" },
        ],
      ],
    },
    {
      name: "each changed thing when the last step names none",
      steps: [add("lid 1"), open("anvil"), note("anvil"), library],
      journeys: [
        [open("anvil"), note("anvil"), library],
        [add("lid 1"), library],
      ],
    },
    {
      name: "a changed thing when the last step names another",
      steps: [open("anvil"), note("anvil"), library, enter("tools")],
      journeys: [[open("anvil"), note("anvil"), enter("tools")]],
    },
  ])("goes straight to $name", ({ steps, journeys }) => {
    expect(direct(steps)).toEqual(journeys);
  });

  it("does not guess when nothing was changed", () => {
    expect(direct([trash, library])).toEqual([]);
  });

  it("guesses only about the last three things", () => {
    expect(direct([add("a1"), add("b2"), add("c3"), add("d4"), library])).toHaveLength(3);
  });
});
