/**
 * A shortened journey must stay one that a person could do. A step that lost its precondition is
 * left out, and one whose surroundings changed is told so, or the observer would expect the
 * wrong thing and report a defect that is not there.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Bare, Step } from "../e2e-real/explorer/domains";
import type { Offer } from "../e2e-real/explorer/offers";
import { fitted, simplified, without } from "../e2e-real/explorer/shorter";

const offering = (...steps: Step[]): Offer[] => steps.map((step) => ({ step, weight: 1 }));
const reload: Step = { act: "reload" };
const open = (model: string): Step => ({ act: "open-model", model });
const upload = (model: string, collection: string | null = null): Step => ({
  act: "upload",
  model,
  collection,
  files: [{ name: `${model}.gcode`, sha256: "" }],
});
const create = (collection: string, taken = false): Step => ({
  act: "create-collection",
  collection,
  taken,
});

const byColleague = (step: Bare): Step => ({ act: "colleague", step });

describe("fitted", () => {
  it.each<{ name: string; offer: Step; wanted: Step; step: Step }>([
    {
      name: "a new name of its own",
      offer: { act: "rename", model: "anvil", to: "hinge 2" },
      wanted: { act: "rename", model: "anvil", to: "lid 9" },
      step: { act: "rename", model: "anvil", to: "lid 9" },
    },
    {
      name: "the trouble around it",
      offer: { act: "delete", model: "anvil" },
      wanted: { act: "delete", model: "anvil", trouble: "double" },
      step: { act: "delete", model: "anvil", trouble: "double" },
    },
    {
      name: "the tags that the Model has now",
      offer: { act: "tag", model: "anvil", tags: [], tag: "petg" },
      wanted: { act: "tag", model: "anvil", tags: ["petg"], tag: "spare" },
      step: { act: "tag", model: "anvil", tags: [], tag: "spare" },
    },
    {
      name: "the collection that the Model leaves now",
      offer: { act: "move", model: "anvil", from: null, to: "tools" },
      wanted: { act: "move", model: "anvil", from: "spares", to: "tools" },
      step: { act: "move", model: "anvil", from: null, to: "tools" },
    },
    {
      name: "the collection that is open now",
      offer: upload("hinge 2", null),
      wanted: upload("lid 9", "tools"),
      step: upload("lid 9", null),
    },
    {
      name: "a name that is taken now",
      offer: create("spares", true),
      wanted: create("tools", true),
      step: create("spares", true),
    },
    {
      name: "the step whose answer was lost",
      offer: { act: "repeat", step: { act: "describe", model: "anvil", text: "now" } },
      wanted: { act: "repeat", step: { act: "describe", model: "anvil", text: "before" } },
      step: { act: "repeat", step: { act: "describe", model: "anvil", text: "now" } },
    },
    {
      name: "the tags that the Model of a colleague has now",
      offer: byColleague({ act: "tag", model: "anvil", tags: [], tag: "petg" }),
      wanted: byColleague({ act: "tag", model: "anvil", tags: ["petg"], tag: "spare" }),
      step: byColleague({ act: "tag", model: "anvil", tags: [], tag: "spare" }),
    },
    {
      name: "the Models that are still there",
      offer: {
        act: "delete-several",
        models: ["anvil", "nut"],
        collections: ["tools"],
        from: null,
      },
      wanted: {
        act: "delete-several",
        models: ["anvil", "lid"],
        collections: ["tools"],
        from: null,
      },
      step: { act: "delete-several", models: ["anvil"], collections: ["tools"], from: null },
    },
  ])("does a step with $name", ({ offer, wanted, step }) => {
    expect(fitted(offering(reload, offer), wanted)).toEqual(step);
  });

  it.each<{ name: string; offers: Offer[]; wanted: Step }>([
    { name: "no such act", offers: offering(reload), wanted: { act: "back" } },
    { name: "another Model", offers: offering(open("anvil")), wanted: open("clamp") },
    {
      name: "a tag that is there already",
      offers: offering({ act: "tag", model: "anvil", tags: ["petg"], tag: "spare" }),
      wanted: { act: "tag", model: "anvil", tags: [], tag: "petg" },
    },
    {
      name: "a move to where it is",
      offers: offering({ act: "move", model: "anvil", from: "tools", to: null }),
      wanted: { act: "move", model: "anvil", from: null, to: "tools" },
    },
    {
      name: "another parent collection",
      offers: offering(create("shelf 2")),
      wanted: create("tools/shelf 9"),
    },
    {
      name: "a repetition of another act",
      offers: offering({ act: "repeat", step: { act: "describe", model: "anvil", text: "x" } }),
      wanted: { act: "repeat", step: { act: "move", model: "anvil", from: null, to: "tools" } },
    },
    {
      name: "a Model that the colleague does not find",
      offers: offering(byColleague({ act: "delete", model: "anvil" })),
      wanted: byColleague({ act: "delete", model: "clamp" }),
    },
    {
      name: "several Models that are all gone",
      offers: offering({ act: "delete-several", models: ["nut"], collections: [], from: null }),
      wanted: { act: "delete-several", models: ["anvil", "lid"], collections: [], from: null },
    },
    {
      name: "the user to do what only the colleague can",
      offers: offering(byColleague({ act: "delete", model: "anvil" })),
      wanted: { act: "delete", model: "anvil" },
    },
  ])("leaves out a step that needs $name", ({ offers, wanted }) => {
    expect(fitted(offers, wanted)).toBeNull();
  });
});

describe("without", () => {
  it("removes a group of steps", () => {
    const steps = [reload, open("anvil"), reload, open("clamp")];
    expect(without(steps, 1, 3)).toEqual([reload, open("clamp")]);
  });

  it("calls a Model by its old name once its renames are gone", () => {
    const steps: Step[] = [
      { act: "rename", model: "anvil", to: "lid 2" },
      { act: "rename", model: "lid 2", to: "hinge 3" },
      open("hinge 3"),
    ];
    expect(without(steps, 0, 2)).toEqual([open("anvil")]);
    expect(without(steps, 0)).toEqual([
      { act: "rename", model: "anvil", to: "hinge 3" },
      open("hinge 3"),
    ]);
  });

  it("calls a collection by its old name wherever it is named", () => {
    const steps: Step[] = [
      { act: "rename-collection", collection: "tools", to: "shelf 2" },
      { act: "open-collection", collection: "shelf 2" },
      create("shelf 2/shelf 4"),
      { act: "move", model: "clamp", from: "shelf 2", to: "shelf 2/shelf 4" },
      { act: "open-collection", collection: "shelf 21" },
    ];
    expect(without(steps, 0)).toEqual([
      { act: "open-collection", collection: "tools" },
      create("tools/shelf 4"),
      { act: "move", model: "clamp", from: "tools", to: "tools/shelf 4" },
      { act: "open-collection", collection: "shelf 21" },
    ]);
  });

  it("calls each of several things by its old name", () => {
    const several = (model: string, collection: string): Step => ({
      act: "delete-several",
      models: [model, "clamp"],
      collections: [collection],
      from: null,
    });
    const steps: Step[] = [
      { act: "rename", model: "anvil", to: "lid 2" },
      { act: "rename-collection", collection: "tools", to: "lid 2" },
      several("lid 2", "lid 2"),
    ];
    expect(without(steps, 0)).toEqual([steps[1], several("anvil", "lid 2")]);
    expect(without(steps, 1)).toEqual([steps[0], several("lid 2", "tools")]);
  });

  it("follows a rename into the step that is repeated", () => {
    const again = (model: string): Step => ({
      act: "repeat",
      step: { act: "describe", model, text: "x" },
    });
    const rename: Step = { act: "rename", model: "anvil", to: "lid 2" };
    expect(without([rename, again("lid 2")], 0)).toEqual([again("anvil")]);
  });
});

describe("without, when a colleague works too", () => {
  const theirRename = byColleague({ act: "rename", model: "anvil", to: "lid 2" });

  it("calls a Model by its old name once the colleague does not rename it", () => {
    expect(without([theirRename, reload, open("lid 2")], 0)).toEqual([reload, open("anvil")]);
  });
  it("corrects the name in what the colleague does", () => {
    const rename: Step = { act: "rename", model: "anvil", to: "lid 2" };
    const theirs = (model: string) => byColleague({ act: "delete", model });
    expect(without([rename, theirs("lid 2")], 0)).toEqual([theirs("anvil")]);
  });
});

describe("simplified", () => {
  it("takes one trouble away at a time", () => {
    const slow: Step = { act: "delete", model: "anvil", trouble: "slow" };
    const lost: Step = { act: "restore", model: "anvil", trouble: "answer-lost" };
    expect(simplified([slow, lost])).toEqual([
      [{ act: "delete", model: "anvil" }, lost],
      [slow, { act: "restore", model: "anvil" }],
    ]);
  });

  it("takes the second tab away with every change of tab", () => {
    const steps: Step[] = [{ act: "open-tab" }, reload, { act: "switch-tab" }, open("anvil")];
    expect(simplified(steps)).toEqual([[reload, open("anvil")]]);
  });

  it("leaves each file out of an upload once", () => {
    const files = ["lid.gcode", "lid.stl"].map((name) => ({ name, sha256: "" }));
    const step = (...own: typeof files): Step => ({
      act: "upload",
      model: "lid",
      collection: null,
      files: own,
    });
    expect(simplified([step(...files)])).toEqual([[step(files[1])], [step(files[0])]]);
  });

  it("has nothing to offer for plain steps", () => {
    expect(simplified([reload, open("anvil")])).toEqual([]);
  });
});
