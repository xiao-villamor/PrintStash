/**
 * A journey turns what its user did, and what they could not do, into verdicts. A step that
 * stays impossible is a defect, even in a check that also meets one written down already.
 */
import { beforeEach, describe, expect, it } from "vitest";
import {
  follow,
  Found,
  Inconclusive,
  newTally,
  NotOffered,
  type Cast,
} from "../e2e-real/explorer/journey";
import type { Known } from "../e2e-real/explorer/known";
import type { Bare, Step } from "../e2e-real/explorer/offers";
import type { Stored } from "../e2e-real/observer/judge";
import type { Special, Verdict } from "../e2e-real/observer/observer";
import type { Outcome } from "../e2e-real/observer/world";

const agrees: Verdict = { verdict: "agrees", judged: ["page name"], ms: 1, workMs: 0 };
const stale: Verdict = {
  verdict: "disagrees",
  discrepancies: [
    { kind: "page-disagrees", subject: "description at /models/1", expected: "new", found: "old" },
  ],
  ms: 1,
  workMs: 0,
};
const known: Known[] = [
  {
    id: "stale",
    reason: "",
    kind: "page-disagrees",
    subject: "^description",
    after: [{ act: "describe" }],
  },
];
const model = (id: number, name: string) => ({
  id,
  name,
  description: "",
  tags: [],
  collection: null,
  favorite: false,
  files: [],
  fileIds: [],
  gcodes: 0,
});
const models = [model(1, "anvil"), model(2, "clamp")];
const change: Step = { act: "describe", model: "anvil", text: "new" };
const lost: Step = { ...change, trouble: "answer-lost" };
const favorite: Step = { act: "favorite", model: "anvil", on: true };

const holding = (...held: typeof models): ReturnType<Cast["observer"]["state"]> => {
  const stored: Stored = { models: held, trash: [], collections: [], trashedCollections: [] };
  const world = { ...stored, trash: [], purged: [], collections: [], orders: [] };
  return { stored, world: { ...world, trashedCollections: [] } };
};

function theatre() {
  const seen = {
    blocks: 0,
    reloads: 0,
    retried: 0,
    verdicts: new Array<Verdict>(),
    checks: new Array<Special>(),
    outcomes: new Array<Outcome>(),
    colleague: new Array<Bare>(),
    state: holding(...models),
  };
  const cast: Cast = {
    user: {
      act: async (step, overtake) => {
        if (step === favorite && seen.blocks > 0) {
          seen.blocks -= 1;
          throw new Error("No such button");
        }
        if (step.trouble === "overtaken") await overtake?.();
        return async () => undefined;
      },
      address: () => "http://page/models/1",
      reload: async () => void (seen.reloads += 1),
      tabs: () => 1,
      isBehind: () => false,
      caughtUp: () => true,
      fallBehind: () => undefined,
      history: async () => ({ back: false, forward: false }),
    },
    observer: {
      record: (intent, outcome) => {
        seen.outcomes.push(outcome);
        return { intent };
      },
      retry: (action) => {
        seen.retried += 1;
        return action;
      },
      check: async (special = {}) => {
        seen.checks.push(special);
        return seen.verdicts.shift() ?? agrees;
      },
      state: () => seen.state,
    },
    colleague: { act: async (step) => void seen.colleague.push(step) },
  };
  return { seen, begin: () => follow(cast, "empty", { known, tally: newTally() }) };
}

describe("a journey", () => {
  let { seen, begin } = theatre();
  beforeEach(() => {
    ({ seen, begin } = theatre());
  });

  describe("with a step its user could not do", () => {
    it("reports it beside a known finding", async () => {
      seen.blocks = Infinity;
      seen.verdicts = [agrees, stale];
      const journey = await begin();
      await journey.take(change);
      const error = await journey.take(favorite).catch((failure: Error) => failure);
      expect(error).toBeInstanceOf(Found);
      expect(error).toMatchObject({ discrepancies: [{ kind: "step-impossible" }] });
    });
    it("does it again once the known finding is out of its way", async () => {
      seen.blocks = 1;
      seen.verdicts = [agrees, stale];
      const journey = await begin();
      await journey.take(change);
      await expect(journey.take(favorite)).resolves.toBeUndefined();
      expect(seen.outcomes).toEqual(["done", "done"]);
    });
    it("reports it at once when nothing else is wrong", async () => {
      seen.blocks = 1;
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Found);
    });
    it("gives no verdict on one that its user was never offered", async () => {
      const journey = await begin();
      const missing: Step = { act: "open-model", model: "never uploaded" };
      await expect(journey.take(missing)).rejects.toBeInstanceOf(NotOffered);
      await expect(journey.take(missing)).rejects.toBeInstanceOf(Inconclusive);
      expect(journey.steps).toEqual([]);
    });
    it("gives no verdict on one that would do something else now", async () => {
      const journey = await begin();
      const tag = { act: "tag" as const, model: "anvil", tags: ["petg"], tag: "spare" };
      await expect(journey.take(tag)).rejects.toBeInstanceOf(NotOffered);
      await expect(journey.take({ ...tag, tags: [] })).resolves.toBeUndefined();
    });
  });

  describe("after a lost answer", () => {
    it.each<{ about: string; next: Step; outcome: Outcome }>([
      { about: "the same Model", next: favorite, outcome: "doubtful" },
      {
        about: "another Model",
        next: { act: "colleague", step: { act: "describe", model: "clamp", text: "x" } },
        outcome: "done",
      },
      { about: "nothing", next: { act: "open-library" }, outcome: "done" },
    ])("a step about $about is $outcome", async ({ next, outcome }) => {
      const journey = await begin();
      await journey.take(lost);
      await journey.take(next);
      expect(seen.outcomes).toEqual(["lost", outcome]);
    });
    it("expects a change of another Model to be saved", async () => {
      const journey = await begin();
      await journey.take({ act: "delete", model: "anvil", trouble: "answer-lost" });
      seen.state = holding(model(1, "clamp"));
      await journey.take({ act: "open-library" });
      await journey.take({ act: "favorite", model: "clamp", on: true });
      expect(seen.outcomes).toEqual(["lost", "done", "done"]);
    });
    it("lets its user do the same once more", async () => {
      const journey = await begin();
      await journey.take(lost);
      await journey.take({ act: "repeat", step: { act: "describe", model: "anvil", text: "new" } });
      expect(seen.retried).toBe(1);
    });
  });

  it("loads a page again after each change, but once for a kind of look", async () => {
    const journey = await begin();
    await journey.take({ act: "open-library" });
    await journey.take({ act: "open-library" });
    await journey.take(change);
    await journey.take(change);
    expect(seen.checks).toEqual([{ reload: true }, { reload: false }, {}, {}]);
  });

  describe("with a colleague", () => {
    it("goes on from a page that knows what they did", async () => {
      const journey = await begin();
      await journey.take({
        act: "colleague",
        step: { act: "describe", model: "clamp", text: "x" },
      });
      expect(seen.colleague).toEqual([{ act: "describe", model: "clamp", text: "x" }]);
      expect(seen.outcomes).toEqual(["done"]);
      expect(seen.checks).toEqual([{ reload: false }]);
      expect(seen.reloads).toBe(1);
    });
    it("lets a change that they overtook be refused aloud", async () => {
      const journey = await begin();
      await journey.take({ ...change, trouble: "overtaken" });
      expect(seen.colleague).toEqual([{ act: "tag", model: "anvil", tags: [], tag: "urgent" }]);
      expect(seen.outcomes).toEqual(["done", "doubtful"]);
      expect(seen.checks).toEqual([{ outdated: true }]);
      expect(seen.reloads).toBe(1);
    });
  });
});
