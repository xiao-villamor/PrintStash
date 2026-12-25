/**
 * A journey turns what its user did, and what they could not do, into verdicts. A step that
 * stays impossible is a defect, even in a check that also meets one written down already.
 */
import { beforeEach, describe, expect, it } from "vitest";
import type { StartState } from "../e2e-real/explorer/act";
import type { Bare, Step } from "../e2e-real/explorer/domains";
import {
  follow,
  Found,
  Inconclusive,
  Unsettled,
  newTally,
  NotOffered,
  Recognised,
  type Cast,
  type Recognise,
} from "../e2e-real/explorer/journey";
import { deletedIn } from "../e2e-real/explorer/colleague";
import { Prevented } from "../e2e-real/explorer/controls";
import { type Known } from "../e2e-real/explorer/known";
import type { Stored } from "../e2e-real/observer/judge";
import type { Doer, Special, Verdict } from "../e2e-real/observer/observer";
import type { Intent, Outcome } from "../e2e-real/observer/world";

const unknown: Recognise = (findings) => findings.map(() => undefined);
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
const withRobin = (): ReturnType<Cast["observer"]["state"]> => {
  const { stored, world } = holding(...models);
  const grants = [{ collection: "tools", role: "edit" as const, deep: true }];
  const inTools = models.map((one) => ({ ...one, collection: "tools" }));
  const robin = { name: "robin", grants, views: [] };
  const given = {
    models: [],
    favorites: [],
    trash: [],
    collections: [],
    trashedCollections: [],
    documents: [],
    documentTrash: [],
    sets: [],
    setTrash: [],
    closedSets: [],
    reached: [],
  };
  return {
    stored: {
      ...stored,
      models: inTools,
      collections: [{ id: 1, path: "tools", address: "tools" }],
      people: [{ ...robin, ...given }],
    },
    world: {
      ...world,
      models: inTools,
      collections: ["tools"],
      people: [robin],
      person: "robin",
    },
  };
};
const change: Step = { act: "describe", model: "anvil", text: "new" };
const lost: Step = { ...change, trouble: "answer-lost" };
const favorite: Step = { act: "favorite", model: "anvil", on: true };

const holding = (...held: typeof models): ReturnType<Cast["observer"]["state"]> => {
  const stored: Stored = { models: held, trash: [], collections: [], trashedCollections: [] };
  const nothing = { trash: [], purged: [], collections: [], orders: [], trashedCollections: [] };
  return { stored, world: { ...nothing, models: held } };
};

function theatre() {
  const seen = {
    blocks: 0,
    blocked: "No such button",
    address: "http://page/models/1",
    reloads: 0,
    reload: async (): Promise<void> => undefined,
    leave: async (): Promise<void> => undefined,
    recognise: unknown,
    known,
    tally: newTally(),
    retried: 0,
    verdicts: new Array<Verdict>(),
    checks: new Array<Special>(),
    outcomes: new Array<Outcome>(),
    asked: new Array<Intent["do"]>(),
    withheld: false,
    doers: new Array<Doer>(),
    colleague: new Array<Bare>(),
    isPrevented: false,
    said: new Array<string>(),
    state: holding(...models),
  };
  const cast: Cast = {
    user: {
      act: async (step, overtake) => {
        if (step.act === "favorite" && seen.blocks > 0) {
          seen.blocks -= 1;
          throw new Error(seen.blocked);
        }
        if (step.trouble === "overtaken" || step.trouble === "barred") await overtake?.();
        if (seen.isPrevented) throw new Prevented("No such button");
        return seen.leave;
      },
      address: () => seen.address,
      reload: async () => {
        seen.reloads += 1;
        await seen.reload();
      },
      tabs: () => 1,
      isBehind: () => false,
      wasWithheld: () => seen.withheld,
      caughtUp: () => true,
      fallBehind: () => undefined,
      history: async () => ({ back: false, forward: false }),
    },
    observer: {
      record: (intent, outcome, by = "user") => {
        seen.outcomes.push(outcome);
        seen.asked.push(intent.do);
        seen.doers.push(by);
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
      said: () => seen.said,
    },
    colleague: { act: async (step) => void seen.colleague.push(step) },
  };
  const begin = (start: StartState = "empty") =>
    follow(cast, start, {
      known: seen.known,
      recognise: (findings, steps) => seen.recognise(findings, steps),
      tally: seen.tally,
    });
  return { seen, begin };
}

describe("a page that does not settle", () => {
  const unsettled = (unended: string | null): Verdict => ({
    verdict: "inconclusive",
    reason: "unsettled",
    detail: "1 requests",
    unended,
    ms: 1,
    workMs: 0,
  });
  it("is told with what it waits for", async () => {
    const { seen, begin } = theatre();
    const journey = await begin();
    seen.verdicts.push(unsettled("GET /api/v1/tags is not answered"));
    await expect(journey.take({ act: "reload" })).rejects.toMatchObject({
      message: "unsettled: 1 requests",
      finding: {
        kind: "page-never-settles",
        subject: "page at /models/1",
        found: "GET /api/v1/tags is not answered",
      },
    });
  });
  it("is no finding when the installation may be why", async () => {
    const { seen, begin } = theatre();
    const journey = await begin();
    seen.verdicts.push(unsettled(null));
    const ended = journey.take({ act: "reload" });
    await expect(ended).rejects.toBeInstanceOf(Inconclusive);
    await expect(ended).rejects.not.toBeInstanceOf(Unsettled);
  });
});

describe("a journey", () => {
  let { seen, begin } = theatre();
  beforeEach(() => {
    ({ seen, begin } = theatre());
  });

  it("expects nothing of a step that its page did not offer", async () => {
    const journey = await begin();
    seen.withheld = true;
    await journey.take(lost);
    expect(seen.asked).toEqual(["look"]);
    expect(journey.situation()).toMatchObject({ lost: null });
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
    it("keeps what the page said, with the step it was in", async () => {
      const journey = await begin();
      seen.said.push("notice: Saved");
      await journey.take(change);
      seen.said.push("PATCH /api/v1/models/1 answered 500");
      seen.blocks = 1;
      seen.said.push("notice: Try again");
      const error = await journey.take(favorite).catch((failure: Error) => failure);
      expect(error).toMatchObject({
        said: [
          "step 0: notice: Saved",
          "step 1: PATCH /api/v1/models/1 answered 500",
          "step 1: notice: Try again",
        ],
      });
    });
    it("reports it at once when nothing else is wrong", async () => {
      seen.blocks = 1;
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Found);
    });
    it("says what was in the way of a click, however late the browser names it", async () => {
      seen.blocks = 1;
      seen.blocked = `locator.click: Timeout. Call log: ${"- waiting ".repeat(60)}- <div class="bar">2 selected</div> from <main>…</main> subtree intercepts pointer events - retrying`;
      const journey = await begin();
      const error = await journey.take(favorite).catch((failure: Error) => failure);
      const found = expect.stringMatching(/^locator\.click.*<div class="bar">2 selected<\/div>/);
      expect(error).toMatchObject({ discrepancies: [{ found }] });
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

  it("offers what is stored after a lost answer, whether the page learned of it or not", async () => {
    const saved: Step = { act: "save-view", view: "view 1", trouble: "answer-lost" };
    seen.state = { ...seen.state, world: { ...seen.state.world, views: ["view 1"] } };
    const journey = await begin();
    seen.address = "http://page/";
    await journey.take({ act: "open-library" });
    await journey.take(saved);
    const acts = journey.offers().map(({ step }) => step.act);
    expect(acts).toEqual(expect.arrayContaining(["rename-view", "delete-view"]));
  });
  it("loads a page again after each change, but once for a kind of look", async () => {
    const journey = await begin();
    await journey.take({ act: "open-library" });
    await journey.take({ act: "open-library" });
    await journey.take(change);
    await journey.take(change);
    expect(seen.checks).toEqual([{ reload: true }, { reload: false }, {}, {}]);
  });

  describe("with something that fails after the check", () => {
    const failing = async () => {
      throw new Error("page.reload: Timeout");
    };
    const overtaken: Step = { ...change, trouble: "overtaken" };
    const wrong: Verdict = {
      ...stale,
      discrepancies: [
        { kind: "missing", subject: "Model anvil", expected: "there", found: "nowhere" },
      ],
    };
    const errorOf = async (step: Step) => {
      const journey = await begin();
      return journey.take(step).catch((failure: Error) => failure);
    };
    it.each<{ what: string; fail: "reload" | "leave"; step: Step }>([
      { what: "the page does not load again", fail: "reload", step: overtaken },
      { what: "the trouble cannot be taken away", fail: "leave", step: change },
    ])("keeps the finding beside it when $what", async ({ fail, step }) => {
      seen[fail] = failing;
      seen.verdicts = [wrong];
      const error = await errorOf(step);
      expect(error).toBeInstanceOf(Found);
      expect(error).toMatchObject({
        discrepancies: [{ kind: "missing" }],
        besides: ["page.reload: Timeout"],
      });
    });
    it("keeps a step that was impossible", async () => {
      seen.blocks = 1;
      seen.reload = failing;
      expect(await errorOf({ ...favorite, trouble: "overtaken" })).toMatchObject({
        discrepancies: [{ kind: "step-impossible" }],
        besides: ["page.reload: Timeout"],
      });
    });
    it("tells a step that was impossible beside another finding", async () => {
      seen.blocks = 1;
      seen.verdicts = [wrong];
      expect(await errorOf(favorite)).toMatchObject({
        discrepancies: [{ kind: "missing" }],
        besides: ["No such button"],
      });
    });
    it("finds nothing if nothing else was wrong", async () => {
      seen.reload = failing;
      const error = await errorOf(overtaken);
      expect(error).toMatchObject({ message: "page.reload: Timeout" });
      expect(error).not.toBeInstanceOf(Found);
    });
  });

  describe("with an open case of the corpus", () => {
    const wrong = (...subjects: string[]): Verdict => ({
      ...stale,
      discrepancies: subjects.map((subject) => ({
        kind: "request-unhandled",
        subject,
        expected: "a notice",
        found: "status 404",
      })),
    });
    beforeEach(() => {
      seen.recognise = (findings) =>
        findings.map(({ subject, kind }) =>
          subject === "GET /lookup" || kind === "step-impossible" ? "the-case" : undefined,
        );
    });
    it("goes on once the page is loaded again", async () => {
      seen.verdicts = [wrong("GET /lookup")];
      const journey = await begin();
      await journey.take(favorite);
      await journey.take(change);
      expect(seen.reloads).toBe(1);
      expect(seen.tally).toMatchObject({ actions: 2, known: {}, cases: { "the-case": 1 } });
      expect(seen.tally.excused).toMatchObject([{ by: ["the-case"], sequence: [favorite] }]);
    });
    it("counts it once for each check", async () => {
      seen.verdicts = [wrong("GET /lookup", "GET /lookup")];
      const journey = await begin();
      await journey.take(favorite);
      expect(seen.tally.cases).toEqual({ "the-case": 1 });
    });
    it("ends when a loaded page still shows it", async () => {
      seen.verdicts = [wrong("GET /lookup"), wrong("GET /lookup")];
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Recognised);
      expect(seen.tally.cases).toEqual({ "the-case": 1 });
    });
    it("ends when it makes a step impossible", async () => {
      seen.blocks = 1;
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Recognised);
      expect(seen.tally.cases).toEqual({ "the-case": 1 });
    });
    it("goes on when it is met while the start is prepared", async () => {
      seen.verdicts = [wrong("GET /lookup")];
      await expect(begin("lived-in")).resolves.toMatchObject({ steps: [] });
      expect(seen.tally.cases).toEqual({ "the-case": 1 });
    });
    it.each([
      { what: "another failure", verdicts: [wrong("GET /models")] },
      { what: "another failure beside it", verdicts: [wrong("GET /lookup", "GET /models")] },
      {
        what: "another failure on the loaded page",
        verdicts: [wrong("GET /lookup"), wrong("GET /models")],
      },
    ])("still reports $what", async ({ verdicts }) => {
      seen.verdicts = verdicts;
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Found);
    });
  });

  describe("with a known finding that changes without its user", () => {
    const badge: Known = {
      id: "badge",
      reason: "",
      kind: "page-disagrees",
      subject: "^status of the printer",
      after: null,
      found: "ready|printing",
    };
    const old: Verdict = {
      ...stale,
      discrepancies: [
        {
          kind: "page-disagrees",
          subject: "status of the printer at /printers/1",
          expected: "printing",
          found: "ready",
        },
      ],
    };
    const standing = (...statuses: string[]) => {
      const state = holding(...models);
      const machines = statuses.map((status, id) => ({
        id,
        name: String(id),
        status,
        drained: false,
        asks: false,
        does: "ready" as const,
        prints: null,
        received: [],
        runs: [],
      }));
      return { ...state, stored: { ...state.stored, workshop: { machines, prints: [] } } };
    };
    beforeEach(() => {
      seen.known = [badge];
      seen.state = standing("ready");
    });
    it("goes on once the page is loaded again", async () => {
      seen.verdicts = [old];
      const journey = await begin();
      await journey.take(favorite);
      expect(seen.tally.known).toEqual({ badge: 1 });
      expect(seen.checks[0].isLasting).toBeDefined();
      expect(seen.checks[1].isLasting).toBeUndefined();
    });
    it("reports it when the loaded page shows it too", async () => {
      seen.verdicts = [old, old];
      const journey = await begin();
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Found);
    });
    it("loads the page once more if a printer changed meanwhile", async () => {
      seen.verdicts = [old, old];
      seen.reload = async () => {
        seen.state = standing(seen.reloads === 1 ? "printing" : "ready");
      };
      const journey = await begin();
      await journey.take(favorite);
      expect(seen.reloads).toBe(2);
      expect(seen.tally.known).toEqual({ badge: 2 });
    });
  });

  describe("with a known finding of its start", () => {
    const unmarked: Verdict = {
      ...stale,
      discrepancies: [
        {
          kind: "field-changed",
          subject: "status of file anvil.gcode of anvil",
          expected: '"known_good"',
          found: '""',
        },
      ],
    };
    beforeEach(() => {
      seen.known = [
        {
          id: "unmarked-at-the-start",
          reason: "",
          kind: "field-changed",
          subject: "^status of file anvil\\.gcode of anvil$",
          found: '""',
          after: "start",
        },
      ];
      seen.verdicts = [unmarked];
    });
    it("goes on when it is met before the first step", async () => {
      const journey = await begin("busy");
      await journey.take(favorite);
      expect(seen.tally.known).toEqual({ "unmarked-at-the-start": 1 });
    });
    it("reports the same after a step", async () => {
      const journey = await begin("empty");
      await expect(journey.take(favorite)).rejects.toBeInstanceOf(Found);
    });
  });

  it("remembers where it met a known finding", async () => {
    seen.verdicts = [stale];
    const journey = await begin();
    await journey.take(change);
    expect(seen.tally.excused).toMatchObject([
      { by: ["stale"], sequence: [change], discrepancies: [{ kind: "page-disagrees" }] },
    ]);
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
    it.each<{ what: string; start: StartState; steps: Step[]; doers: Doer[] }>([
      {
        what: "their own step",
        start: "empty",
        steps: [{ act: "colleague", step: { act: "describe", model: "clamp", text: "x" } }, change],
        doers: ["colleague", "user"],
      },
      {
        what: "what they do before a change is saved",
        start: "empty",
        steps: [{ ...change, trouble: "overtaken" }],
        doers: ["colleague", "user"],
      },
      {
        what: "what they delete before the journey",
        start: "lived-in",
        steps: [],
        doers: deletedIn("lived-in").map(() => "colleague"),
      },
      { what: "what they set up", start: "busy", steps: [], doers: ["colleague"] },
    ])("tells the observer that they did $what", async ({ start, steps, doers }) => {
      const journey = await begin(start);
      for (const step of steps) await journey.take(step);
      expect(seen.doers).toEqual(doers);
    });
    it("does not load the page again when a right was withdrawn, which must stop at once", async () => {
      seen.state = withRobin();
      const journey = await begin();
      await journey.take({
        act: "colleague",
        step: { act: "withdraw", person: "robin", collection: "tools" },
      });
      expect(seen.reloads).toBe(0);
    });
    it("expects nothing of what somebody tried without the right to it", async () => {
      seen.state = withRobin();
      const journey = await begin();
      await journey.take({
        act: "colleague",
        step: { act: "overstep", person: "robin", collection: "tools", tries: "delete" },
      });
      expect(seen.outcomes).toEqual(["refused"]);
    });
    it.each([
      { what: "is refused", isPrevented: false, outcomes: ["done", "refused"] },
      { what: "cannot be saved any more", isPrevented: true, outcomes: ["done"] },
    ])(
      "goes on when a change $what after its right is taken away",
      async ({ isPrevented, outcomes }) => {
        seen.state = withRobin();
        seen.isPrevented = isPrevented;
        const journey = await begin();
        await journey.take({ ...change, trouble: "barred" });
        expect(seen.colleague).toEqual([
          { act: "grant", person: "robin", collection: "tools", role: "view", deep: true },
        ]);
        expect(seen.outcomes).toEqual(outcomes);
        expect(seen.checks).toEqual([{ outdated: true }]);
        expect(seen.reloads).toBe(1);
      },
    );
    it("finds a start that is wrong before the first step", async () => {
      seen.verdicts.push(stale);
      await expect(begin("busy")).rejects.toThrow(Found);
      expect(seen.checks).toEqual([{ reload: false }]);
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
