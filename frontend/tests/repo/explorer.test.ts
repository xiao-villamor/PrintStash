/**
 * The explorer decides which steps a generator may choose and what a run may claim. A step
 * its user could not do is a false alarm, and an empty run must not read as proof.
 */
import { describe, expect, it } from "vitest";
import type { Host } from "../e2e-real/explorer/generator";
import { newTally, type Finding } from "../e2e-real/explorer/journey";
import { covering, knownFindings, type Known } from "../e2e-real/explorer/known";
import {
  artifact,
  contentOf,
  intentOf,
  offersFor,
  outcomeOf,
  pick,
  stateOf,
  WEIGHTS,
  type Act,
  type Place,
  type Situation,
  type Step,
} from "../e2e-real/explorer/offers";
import { EXIT, summarize, type Run } from "../e2e-real/explorer/report";
import { generator } from "../e2e-real/explorer/seeded";
import { sameEnd, shorten } from "../e2e-real/explorer/shorten";
import type { Discrepancy } from "../e2e-real/observer/judge";
import { results, type Model, type World } from "../e2e-real/observer/world";

const model = (name: string, collection: string | null = null): Model => ({
  id: 1,
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
  files: [artifact(`${name}.gcode`)],
});
const world: World = {
  models: [model("anvil"), model("clamp", "tools")],
  trash: [{ id: 3, name: "wedge", contents: model("wedge") }],
  purged: [],
  collections: ["tools", "tools/small"],
  trashedCollections: [{ collection: "old", paths: ["old"] }],
  orders: [],
};
const root: Place = { page: "library", collection: null, filtered: false };
const at = (place: Place, changes: Partial<Situation> = {}): Situation => ({
  world,
  place,
  tabs: 1,
  back: false,
  forward: false,
  serial: 7,
  lost: null,
  ...changes,
});
const PLACES: { name: string; place: Place }[] = [
  { name: "the Library", place: root },
  { name: "a collection", place: { page: "library", collection: "tools", filtered: false } },
  { name: "a filtered Library", place: { page: "library", collection: null, filtered: true } },
  { name: "a Model", place: { page: "model", model: "anvil" } },
  { name: "Trash", place: { page: "trash" } },
  { name: "another page", place: { page: "elsewhere" } },
];
const stepsAt = (situation: Situation) => offersFor(situation).map(({ step }) => step);
const actsAt = (situation: Situation) => new Set(stepsAt(situation).map(({ act }) => act));

describe("offers", () => {
  it.each(PLACES)("are all possible in the observer's model at $name", ({ place }) => {
    const steps = stepsAt(at(place, { back: true, forward: true }));
    expect(steps.length).toBeGreaterThan(3);
    for (const step of steps) expect(() => results(world, intentOf(step))).not.toThrow();
  });
  it("cover every act somewhere", () => {
    const lost: Step = { act: "describe", model: "anvil", text: "x", trouble: "answer-lost" };
    const acts = PLACES.flatMap(({ place }) => [
      ...actsAt(at(place, { back: true, forward: true, lost })),
      ...actsAt(at(place, { tabs: 2 })),
    ]);
    expect(new Set(acts)).toEqual(new Set(Object.keys(WEIGHTS)));
  });
  it.each<{ act: Act; place: Place }>([
    { act: "rename", place: root },
    { act: "restore", place: root },
    { act: "upload", place: { page: "model", model: "anvil" } },
    { act: "open-model", place: { page: "library", collection: null, filtered: true } },
    { act: "back", place: root },
    { act: "switch-tab", place: root },
    { act: "repeat", place: root },
  ])("leave out $act where its user could not do it", ({ act, place }) => {
    expect(actsAt(at(place))).not.toContain(act);
  });
  it("list only the Models of the open collection", () => {
    const opened = stepsAt(at({ page: "library", collection: "tools", filtered: false }));
    expect(opened).toContainEqual({ act: "open-model", model: "clamp" });
    expect(opened).not.toContainEqual({ act: "open-model", model: "anvil" });
  });
  it("give an act its weight however many steps it has", () => {
    const total = offersFor(at({ page: "trash" }))
      .filter(({ step }) => step.act === "restore")
      .reduce((sum, { weight }) => sum + weight, 0);
    expect(total).toBeCloseTo(WEIGHTS.restore);
  });
  it("let the user repeat a step only while its answer is lost", () => {
    const lost: Step = { act: "upload", model: "a", collection: null, files: [], trouble: "slow" };
    expect(stepsAt(at(root, { lost }))[0]).toEqual({
      act: "repeat",
      step: { act: "upload", model: "a", collection: null, files: [] },
    });
  });
  it.each([
    { fraction: 0, index: 0 },
    { fraction: 0.49, index: 0 },
    { fraction: 0.51, index: 1 },
    { fraction: 1, index: 1 },
  ])("are picked by weight at $fraction", ({ fraction, index }) => {
    const steps: Step[] = [{ act: "reload" }, { act: "back" }];
    const offers = steps.map((step) => ({ step, weight: 2 }));
    expect(pick(offers, fraction)).toBe(steps[index]);
  });
});

describe("steps", () => {
  it.each<{ step: Step; outcome: string }>([
    { step: { act: "reload" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "double" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "slow" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "refused" }, outcome: "refused" },
    { step: { act: "delete", model: "anvil", trouble: "answer-lost" }, outcome: "lost" },
    { step: { act: "delete", model: "anvil", trouble: "request-lost" }, outcome: "lost" },
    { step: { act: "create-collection", collection: "tools", taken: true }, outcome: "refused" },
  ])("end as $outcome for $step", ({ step, outcome }) => {
    expect(outcomeOf(step)).toBe(outcome);
  });
  it("have files whose bytes depend only on their name", () => {
    expect(contentOf("a.gcode")).toEqual(contentOf("a.gcode"));
    expect(artifact("a.gcode").sha256).not.toBe(artifact("b.gcode").sha256);
  });
  it("lead to one state whatever the names are", () => {
    const renamed = { ...world, models: [model("bolt"), model("nut", "tools")] };
    expect(stateOf(at(root, { world: renamed }))).toBe(stateOf(at(root)));
    expect(stateOf(at(root, { tabs: 2 }))).not.toBe(stateOf(at(root)));
  });
});

describe("known findings", () => {
  const stale: Known = {
    id: "stale",
    reason: "The tree keeps the old name.",
    kind: "page-disagrees",
    subject: "^tree at ",
    after: [{ act: "rename" }],
  };
  const found: Discrepancy = {
    kind: "page-disagrees",
    subject: "tree at /models/1",
    expected: "bolt, tools",
    found: "anvil, tools",
  };
  const rename: Step = { act: "rename", model: "anvil", to: "bolt" };

  it("cover the discrepancy their step caused", () => {
    expect(covering([stale], found, [rename, { act: "back" }])).toBe(stale);
  });
  it.each<{ but: string; discrepancy: Discrepancy; recent: Step[] }>([
    { but: "another kind", discrepancy: { ...found, kind: "missing" }, recent: [rename] },
    { but: "another subject", discrepancy: { ...found, subject: "name at /" }, recent: [rename] },
    { but: "no such step", discrepancy: found, recent: [{ act: "reload" }] },
    {
      but: "other names",
      discrepancy: { ...found, expected: "cap, tools", found: "tools" },
      recent: [rename],
    },
  ])("do not cover $but", ({ discrepancy, recent }) => {
    expect(covering([stale], discrepancy, recent)).toBeUndefined();
  });
  it("cover a trouble only where it is named", () => {
    const lost: Known = { ...stale, after: [{ act: "rename", trouble: "answer-lost" }] };
    expect(covering([lost], found, [rename])).toBeUndefined();
    expect(covering([lost], found, [{ ...rename, trouble: "answer-lost" }])).toBe(lost);
  });
  it("each say why they are accepted", () => {
    const written = knownFindings();
    expect(new Set(written.map(({ id }) => id)).size).toBe(written.length);
    for (const { reason, after } of written) {
      expect(reason.length).toBeGreaterThan(40);
      expect(after.length).toBeGreaterThan(0);
    }
  });
});

describe("report", () => {
  const finding: Finding = { kind: "missing", subject: "Model a", expected: "there", found: "no" };
  const run = (changes: Partial<Run> = {}): Run => ({
    discoveries: [],
    inconclusive: [],
    journeys: 10,
    ms: 60_000,
    tally: { ...newTally(), actions: 40, judgedPage: 38, judgedNoPage: 2 },
    ...changes,
  });

  it("says how little finding nothing means", () => {
    const { verdict, message, checks } = summarize(run());
    expect(EXIT[verdict]).toBe(0);
    expect(message).toBe("nothing found in 40 actions");
    expect(checks).toMatchObject({ judgedPage: 38, judgedNoPage: 2 });
  });
  it.each([
    { why: "no check judged a page", changes: { tally: { ...newTally(), actions: 9 } } },
    { why: "too many journeys had no verdict", changes: { inconclusive: ["a", "b", "c"] } },
  ])("gives no verdict when $why", ({ changes }) => {
    expect(EXIT[summarize(run(changes)).verdict]).toBe(2);
  });
  it("reports the shortest discovery with the time to the first", () => {
    const long: Step[] = [{ act: "reload" }, { act: "back" }];
    const discoveries = [
      { sequence: long, discrepancies: [finding], ms: 900 },
      { sequence: long.slice(1), discrepancies: [finding], ms: 5_000 },
    ];
    const summary = summarize(run({ discoveries, inconclusive: ["a", "b", "c"] }));
    expect(EXIT[summary.verdict]).toBe(1);
    expect(summary).toMatchObject({
      sequence: [{ act: "back" }],
      msToDiscrepancy: 900,
      firstLength: 2,
      expected: ["Model a: there"],
      observed: ["missing: no"],
    });
  });
});

describe("shortening", () => {
  const walk = ["a", "b", "c", "d", "e", "f", "g"].map((collection): Step => ({
    act: "open-collection",
    collection,
  }));
  const names = (steps: Step[]) =>
    steps.map((step) => (step.act === "open-collection" ? step.collection : step.act)).join("");
  const always = () => true;

  it.each(["g", "bg", "bdg", "abcdefg"])("keeps only the steps that matter, %s", async (needed) => {
    const fails = async (steps: Step[]) => [...needed].every((name) => names(steps).includes(name));
    expect(names(await shorten(walk, { fails, open: always }))).toBe(needed);
  });
  it("gives the shortest so far when time is up", async () => {
    let tries = 0;
    const fails = async (steps: Step[]) => names(steps).includes("g") && (tries += 1) > 0;
    const left = await shorten(walk, { fails, open: () => tries < 1 });
    expect(left.length).toBeLessThan(walk.length);
    expect(names(left)).toContain("g");
  });
  it("does not take another failure for the same one", () => {
    const end = (kind: Finding["kind"], subject: string): Finding[] => [
      { kind, subject, expected: "", found: "" },
    ];
    const stale = end("page-disagrees", "tree at /models/1");
    expect(sameEnd(stale, end("page-disagrees", "tree at /models/3"))).toBe(true);
    expect(sameEnd(stale, end("page-disagrees", "name at /models/1"))).toBe(false);
    expect(sameEnd(stale, end("step-impossible", "tree at /models/1"))).toBe(false);
    expect(sameEnd(stale, [])).toBe(false);
  });
});

describe("seeded generator", () => {
  const play = async (seed: number) => {
    const taken: Step[][] = [];
    const host: Host = {
      seed,
      length: 6,
      tools: "",
      weights: WEIGHTS,
      pick,
      msLeft: () => 1,
      open: () => taken.length < 3,
      journey: async (perform) => {
        const steps: Step[] = [];
        await perform({
          offers: () => offersFor(at(root, { serial: steps.length + 1 })),
          take: async (step) => void steps.push(step),
        });
        taken.push(steps);
      },
    };
    await generator.explore(host);
    return taken;
  };
  it("chooses the same journeys for the same seed", async () => {
    const journeys = await play(158);
    expect(journeys.map((steps) => steps.length)).toEqual([6, 6, 6]);
    expect(await play(158)).toEqual(journeys);
    expect(await play(159)).not.toEqual(journeys);
  });
});
