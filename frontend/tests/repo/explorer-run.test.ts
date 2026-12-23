/**
 * A run says what it found and leaves nothing behind. It must not read as proof when somebody
 * stopped it, and a journey without a verdict must not pass for a good one.
 */
import { beforeEach, describe, expect, it } from "vitest";
import type { StartState } from "../e2e-real/explorer/colleague";
import { Found, Inconclusive, NotOffered, type Finding } from "../e2e-real/explorer/journey";
import type { Step } from "../e2e-real/explorer/offers";
import { replayOf } from "../e2e-real/explorer/replay";
import { summarize } from "../e2e-real/explorer/report";
import { explore, type Machine, type Plan } from "../e2e-real/explorer/run";
import { generator as seeded } from "../e2e-real/explorer/seeded";

type Scene = { home: string; start: StartState };

function computer() {
  const running = new Set<string>();
  const used = new Set<string>();
  const played: (Scene & { steps: Step[] })[] = [];
  const does = {
    launch: async (): Promise<void> => undefined,
    take: async (_step: Step, _journey: number): Promise<void> => undefined,
  };
  const machine: Machine<Scene> = {
    prepare: async (home, start) => {
      if (used.has(home)) throw new Error(`${home} is in use`);
      running.add(home);
      return { home, start };
    },
    clean: async (home) => void running.delete(home),
    launch: async () => {
      await does.launch();
      running.add("browser");
      return {
        version: "1",
        isAlive: () => true,
        close: async () => void running.delete("browser"),
        begin: async ({ home, start }, { tally }) => {
          const steps: Step[] = [];
          used.add(home);
          const journey = played.push({ home, start, steps });
          return {
            steps,
            start,
            situation: () => ({
              world: {
                models: [],
                trash: [],
                purged: [],
                collections: [],
                trashedCollections: [],
                orders: [],
              },
              place: { page: "trash" },
              tabs: 1,
              back: false,
              forward: false,
              serial: 1,
              lost: null,
            }),
            offers: () => [{ step: { act: "open-trash" }, weight: 1 }],
            take: async (step) => {
              steps.push(step);
              tally.actions += 1;
              tally.judgedPage += 1;
              await does.take(step, journey);
            },
            end: async () => void used.delete(home),
          };
        },
      };
    },
  };
  return { running, played, does, machine };
}

const finding: Finding = { kind: "missing", subject: "Model a", expected: "there", found: "no" };
const other: Finding = { ...finding, kind: "console-error" };
const trash: Step = { act: "open-trash" };

describe("a run", () => {
  let cancelled = new AbortController();
  let scene = computer();
  const plan = (changes: Partial<Plan> = {}): Plan => ({
    generator: seeded,
    seed: 1,
    budget: 60_000,
    most: 3,
    length: 2,
    starts: ["stocked", "empty"],
    homes: ["one", "two"],
    tools: "",
    signal: cancelled.signal,
    say: () => undefined,
    ...changes,
  });
  const steps = () => scene.played.map((journey) => journey.steps.length);
  beforeEach(() => {
    cancelled = new AbortController();
    scene = computer();
  });

  it("makes as many whole journeys as it was asked for", async () => {
    const run = await explore(plan(), scene.machine);
    expect(steps()).toEqual([2, 2, 2]);
    expect(run).toMatchObject({ journeys: 3, stopped: false, inconclusive: [] });
    expect([...scene.running]).toEqual([]);
  });
  it("begins from each start in turn, with one installation ready while another is used", async () => {
    await explore(plan(), scene.machine);
    expect(scene.played.map(({ start }) => start)).toEqual(["stocked", "empty", "stocked"]);
    expect(scene.played.map(({ home }) => home)).toEqual(["one", "two", "one"]);
  });
  it("gives no verdict when it is stopped", async () => {
    scene.does.take = async () => cancelled.abort(new Error("Cancelled by SIGTERM"));
    const run = await explore(plan(), scene.machine);
    expect(steps()).toEqual([1]);
    expect([...scene.running]).toEqual([]);
    expect(summarize(run)).toMatchObject({
      verdict: "inconclusive",
      message: "no verdict after 1 actions: the run was stopped",
    });
  });
  it("leaves nothing behind when the browser does not start", async () => {
    scene.does.launch = async () => {
      throw new Error("No browser");
    };
    await expect(explore(plan(), scene.machine)).rejects.toThrow("No browser");
    expect([...scene.running]).toEqual([]);
  });
  it("stops at a discrepancy that it can play again", async () => {
    scene.does.take = async (_step, journey) => {
      if (journey === 2) throw new Found([finding]);
    };
    const { discoveries } = await explore(plan(), scene.machine);
    expect(scene.played.length).toBe(2);
    expect(discoveries).toMatchObject([
      { sequence: [trash], startState: "empty", discrepancies: [finding] },
    ]);
  });

  describe("with a journey without a verdict", () => {
    const silent = (...journeys: number[]) => {
      scene.does.take = async (_step, journey) => {
        if (journeys.includes(journey)) throw new Inconclusive("unsettled: 1 requests");
      };
    };
    it("plays it again from the same start", async () => {
      silent(1);
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(scene.played.map(({ start, home }) => [start, home])).toEqual([
        ["stocked", "one"],
        ["stocked", "one"],
      ]);
      expect(run).toMatchObject({ journeys: 1, inconclusive: [] });
    });
    it("leaves the next installation ready while it does", async () => {
      silent(1);
      const run = await explore(plan(), scene.machine);
      expect(scene.played.map(({ home }) => home)).toEqual(["one", "one", "two", "one"]);
      expect(run).toMatchObject({ journeys: 3, inconclusive: [] });
    });
    it("says so when it had none again", async () => {
      silent(1, 2);
      const run = await explore(plan(), scene.machine);
      expect(run.inconclusive).toEqual(["unsettled: 1 requests"]);
      expect(summarize(run).verdict).toBe("inconclusive");
    });
    it("does not play again what its user could not do", async () => {
      scene.does.take = async () => {
        throw new NotOffered("the user could not purge here");
      };
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(scene.played.length).toBe(1);
      expect(run.inconclusive.length).toBe(1);
    });
  });

  describe("of a stored sequence", () => {
    const sequence: Step[] = [{ act: "reload" }, trash];
    const replay = async (stored: Finding[] | undefined, found: Finding[], shorter = false) => {
      scene.does.take = async (step) => {
        if (step.act === "open-trash" && found.length) throw new Found(found);
      };
      const { generator, ended } = replayOf(
        { seed: 1, startState: "empty", sequence, discrepancies: stored },
        shorter,
      );
      const most = shorter ? Infinity : 1;
      const run = await explore(plan({ generator, most, homes: ["one"] }), scene.machine);
      return { ended: ended(), verdict: summarize(run).verdict, found: run.discoveries };
    };
    it.each([
      { why: "the same", stored: [finding], found: [finding], ended: "found again" },
      { why: "another", stored: [finding], found: [other], ended: "another one was found" },
      { why: "nothing", stored: [finding], found: [], ended: "not found" },
      { why: "a first one", stored: undefined, found: [finding], ended: "none was stored" },
    ])("compares $why with what was stored", async ({ stored, found, ended }) => {
      const end = await replay(stored, found);
      expect(end.ended).toBe(ended);
      expect(end.verdict).toBe(found.length ? "discrepancy" : "nothing found");
    });
    it("shortens it while it ends in the same", async () => {
      const { found } = await replay([finding], [finding], true);
      expect(found.map((one) => one.sequence.length)).toEqual([2, 1]);
    });
    it("does not shorten another discrepancy than the stored one", async () => {
      const { found } = await replay([finding], [other], true);
      expect(found.map((one) => one.sequence.length)).toEqual([2]);
    });
  });
});
