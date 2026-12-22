/**
 * A run says what it found and leaves nothing behind. It must not read as proof when somebody
 * stopped it, and a journey without a verdict must not pass for a good one.
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { StartState } from "../e2e-real/explorer/colleague";
import { Found, Inconclusive, NotOffered, type Finding } from "../e2e-real/explorer/journey";
import type { Step } from "../e2e-real/explorer/offers";
import { openPlayer } from "../e2e-real/explorer/player";
import { endOf, replayOf, type Ended } from "../e2e-real/explorer/replay";
import { summarize, type Replay } from "../e2e-real/explorer/report";
import { explore, type Plan } from "../e2e-real/explorer/run";
import type { Machine } from "../e2e-real/explorer/scenes";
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
    const stored: Replay = {
      seed: 1,
      startState: "empty",
      sequence: [{ act: "reload" }, trash],
      discrepancies: [finding],
    };
    const replay = async (found: Finding[], changes: Partial<Replay> = {}) => {
      const one = { ...stored, ...changes };
      scene.does.take = async (step) => {
        if (step.act === "open-trash" && found.length) throw new Found(found);
      };
      const generator = replayOf(one);
      const run = await explore(plan({ generator, most: 1, homes: ["one"] }), scene.machine);
      const summary = summarize(run);
      return { ended: endOf(one, summary), verdict: summary.verdict };
    };
    it.each<{ why: string; found: Finding[]; changes: Partial<Replay>; ended: Ended }>([
      { why: "the same", found: [finding], changes: {}, ended: "found again" },
      {
        why: "the same of another Model",
        found: [{ ...finding, subject: "Model b" }],
        changes: {},
        ended: "found again",
      },
      { why: "another", found: [other], changes: {}, ended: "another one was found" },
      { why: "nothing", found: [], changes: {}, ended: "not found" },
      {
        why: "only a consequence",
        found: [finding],
        changes: { discrepancies: [other, finding] },
        ended: "another one was found",
      },
      {
        why: "the same before the last step",
        found: [finding],
        changes: { sequence: [{ act: "reload" }, trash, { act: "reload" }] },
        ended: "another one was found",
      },
      {
        why: "a first one",
        found: [finding],
        changes: { discrepancies: undefined },
        ended: "none was stored",
      },
    ])("compares $why with what was stored", async ({ found, changes, ended }) => {
      const end = await replay(found, changes);
      expect(end.ended).toBe(ended);
      expect(end.verdict).toBe(found.length ? "discrepancy" : "nothing found");
    });
    it("says nothing about a sequence whose steps are not possible any more", async () => {
      scene.does.take = async () => {
        throw new NotOffered("the user could not reload here");
      };
      const run = await explore(
        plan({ generator: replayOf(stored), most: 1, homes: ["one"] }),
        scene.machine,
      );
      expect(endOf(stored, summarize(run))).toBe("no verdict");
    });
  });
});

describe("a player of given journeys", () => {
  let out = "";
  let stopped = new AbortController();
  let scene = computer();
  beforeEach(() => {
    out = mkdtempSync(join(tmpdir(), "player-"));
    stopped = new AbortController();
    scene = computer();
  });
  afterEach(() => rmSync(out, { recursive: true, force: true }));
  const open = (always: StartState | null) =>
    openPlayer(scene.machine, { out, always, signal: stopped.signal });
  const once = { sequence: [trash], startState: "stocked" as const, known: [] };
  const homes = () => scene.played.map(({ home }) => basename(home));
  const running = () => [...scene.running].map((one) => basename(one));

  it("uses one installation while the next is made ready", async () => {
    const player = await open("stocked");
    for (const _time of [1, 2, 3]) await player.play(once);
    expect(homes()).toEqual(["one", "two", "one"]);
    await player.close();
    expect(running()).toEqual([]);
  });
  it("begins each journey of the corpus from its own start", async () => {
    const player = await open(null);
    await player.play(once);
    await player.play({ ...once, startState: "empty" });
    expect(scene.played.map(({ start }) => start)).toEqual(["stocked", "empty"]);
    expect(homes()).toEqual(["one", "one"]);
    await player.close();
  });
  it("confirms in an installation that never existed, which it then removes", async () => {
    const player = await open("stocked");
    await player.playNew(once);
    await player.playNew(once);
    expect(homes()).toEqual(["new-1", "new-2"]);
    expect(running().filter((home) => home.startsWith("new"))).toEqual([]);
    await player.close();
  });
  it("leaves out the steps that are not possible", async () => {
    const player = await open(null);
    const attempt = await player.play({ ...once, sequence: [{ act: "back" }, trash] });
    expect(attempt).toEqual({ end: "agrees", taken: [trash] });
    await player.close();
  });
  it("gives nothing private in what it found", async () => {
    scene.does.take = async () => {
      throw new Found([{ ...finding, found: "sent to someone@mail.example.org" }]);
    };
    const player = await open(null);
    expect(await player.play(once)).toMatchObject({
      end: "found",
      taken: [trash],
      discrepancies: [{ found: "sent to [email]" }],
    });
    await player.close();
  });
  it("says why a journey has no verdict", async () => {
    scene.does.take = async () => {
      throw new Inconclusive("unsettled: 1 requests");
    };
    const player = await open(null);
    expect(await player.play(once)).toMatchObject({
      end: "inconclusive",
      reason: "unsettled: 1 requests",
    });
    await player.close();
  });
  it("gives no answer once somebody stopped it", async () => {
    scene.does.take = async () => stopped.abort(new Error("Cancelled by SIGTERM"));
    const player = await open("stocked");
    await expect(player.play(once)).rejects.toThrow("SIGTERM");
    await player.close();
    expect(running()).toEqual([]);
  });
  it("leaves nothing behind when the first installation does not start", async () => {
    scene.machine.prepare = async () => {
      throw new Error("No space left");
    };
    await expect(open("stocked")).rejects.toThrow("No space left");
    expect(running()).toEqual([]);
  });
});
