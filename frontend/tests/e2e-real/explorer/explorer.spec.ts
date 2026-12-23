/**
 * The explorer's user must be able to do what they are offered on a page as it really is. A
 * step that only the test's own hands cannot do would be reported as a defect of the product.
 */
import { test, expect } from "@playwright/test";
import { finish } from "../harness/journey";
import type { StartState } from "./colleague";
import { newTally } from "./journey";
import { knownFindings } from "./known";
import { machine } from "./machine";
import type { Step } from "./offers";

const SEQUENCES: { what: string; start: StartState; steps: Step[] }[] = [
  {
    what: "a collection after a search took the place of the tree",
    start: "stocked",
    steps: [
      { act: "search", text: "nothing like it" },
      { act: "clear-filters" },
      { act: "open-collection", collection: "tools" },
      { act: "search", text: "nothing like it" },
      { act: "clear-filters" },
      { act: "delete-collection", collection: "tools" },
    ],
  },
  {
    what: "a Model whose first new name was not saved",
    start: "stocked",
    steps: [
      { act: "open-model", model: "anvil" },
      { act: "rename", model: "anvil", to: "Bracket mk 6", trouble: "request-lost" },
      { act: "rename", model: "anvil", to: "gear, small 7" },
      { act: "rename", model: "gear, small 7", to: "hinge 8", trouble: "refused" },
      { act: "open-library" },
    ],
  },
  {
    what: "a move that is repeated because no answer came",
    start: "stocked",
    steps: [
      { act: "open-model", model: "anvil" },
      { act: "move", model: "anvil", from: null, to: "tools", trouble: "answer-lost" },
      { act: "repeat", step: { act: "move", model: "anvil", from: null, to: "tools" } },
      { act: "move", model: "anvil", from: "tools", to: null, trouble: "request-lost" },
      { act: "repeat", step: { act: "move", model: "anvil", from: "tools", to: null } },
    ],
  },
  {
    what: "a Library that shows only favorites",
    start: "stocked",
    steps: [
      { act: "open-collection", collection: "tools" },
      { act: "open-model", model: "clamp" },
      { act: "favorite", model: "clamp", on: true },
      { act: "open-library" },
      { act: "filter-favorites" },
      { act: "clear-filters" },
    ],
  },
  {
    what: "a Model that a colleague changes too",
    start: "lived-in",
    steps: [
      { act: "colleague", step: { act: "describe", model: "clamp", text: "Theirs" } },
      { act: "open-trash" },
      { act: "restore", model: "bolt" },
      { act: "open-library" },
      { act: "open-model", model: "bolt" },
      { act: "describe", model: "bolt", text: "Mine", trouble: "overtaken" },
      { act: "favorite", model: "bolt", on: true, trouble: "overtaken" },
      { act: "colleague", step: { act: "delete", model: "clamp" } },
    ],
  },
];

for (const { what, start, steps } of SEQUENCES)
  test(`the explorer's user works with ${what}`, async ({ browserName }, info) => {
    const home = info.outputPath(`installation-${browserName}`);
    const { signal } = new AbortController();
    const tally = newTally();
    try {
      const scene = await machine.prepare(home, start, { used: false, signal });
      const player = await machine.launch();
      try {
        const journey = await player.begin(scene, {
          known: knownFindings(),
          recognise: () => [],
          tally,
        });
        for (const step of steps) await journey.take(step);
        await journey.end();
      } finally {
        await player.close();
      }
      expect(tally).toMatchObject({ actions: steps.length, known: {} });
    } finally {
      await finish(home, info);
    }
  });
