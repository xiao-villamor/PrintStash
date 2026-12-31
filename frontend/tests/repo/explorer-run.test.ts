/**
 * A run says what it found and leaves nothing behind. It must not read as proof when somebody
 * stopped it, and a journey without a verdict must not pass for a good one.
 */
// @vitest-environment node
import { mkdirSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { StartState } from "../e2e-real/explorer/act";
import type { Step } from "../e2e-real/explorer/domains";
import type { Case } from "../e2e-real/explorer/corpus";
import {
  Found,
  Inconclusive,
  NotOffered,
  Recognised,
  Unsettled,
  type Excused,
  type Finding,
  type Notes,
} from "../e2e-real/explorer/journey";
import { openPlayer } from "../e2e-real/explorer/player";
import { endOf, replayed, replayOf, type Ended } from "../e2e-real/explorer/replay";
import { EXIT, summarize, type Replay } from "../e2e-real/explorer/report";
import { explore, exploreIn, type Plan } from "../e2e-real/explorer/run";
import type { Machine } from "../e2e-real/explorer/scenes";
import { generator as seeded } from "../e2e-real/explorer/seeded";

type Scene = { home: string; start: StartState };

const NOTHING = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};

function computer() {
  const running = new Set<string>();
  const used = new Set<string>();
  const played: (Scene & { steps: Step[] })[] = [];
  const does = {
    launch: async (): Promise<void> => undefined,
    close: async (): Promise<void> => undefined,
    clean: async (_home: string): Promise<void> => undefined,
    begin: async (_journey: number, _notes: Notes): Promise<void> => undefined,
    finish: async (_journey: number): Promise<void> => undefined,
    owed: (_steps: Step[], _journey: number): Step[] => [],
    take: async (_step: Step, _journey: number): Promise<void> => undefined,
  };
  const machine: Machine<Scene> = {
    prepare: async (home, start) => {
      if (used.has(home)) throw new Error(`${home} is in use`);
      running.add(home);
      return { home, start };
    },
    clean: async (home) => {
      await does.clean(home);
      running.delete(home);
    },
    launch: async () => {
      await does.launch();
      running.add("browser");
      return {
        version: "1",
        isAlive: () => true,
        close: async () => {
          await does.close();
          running.delete("browser");
        },
        begin: async ({ home, start }, notes) => {
          const { tally } = notes;
          const steps: Step[] = [];
          const journey = played.push({ home, start, steps });
          await does.begin(journey, notes);
          used.add(home);
          return {
            steps,
            start,
            situation: () => ({
              world: NOTHING,
              whole: NOTHING,
              place: { page: "trash" },
              tabs: 1,
              back: false,
              forward: false,
              serial: 1,
              lost: null,
            }),
            offers: () => [{ step: { act: "open-trash" }, weight: 1 }],
            owed: () =>
              does.owed(steps, journey).map((step) => ({ step, what: `what ${step.act} is for` })),
            take: async (step) => {
              steps.push(step);
              tally.actions += 1;
              tally.judgedPage += 1;
              await does.take(step, journey);
            },
            finish: async () => does.finish(journey),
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
    focus: "all",
    shows: 0,
    generator: seeded,
    seed: 1,
    budget: 60_000,
    most: 3,
    length: 2,
    starts: ["stocked", "empty"],
    homes: ["one", "two"],
    tools: "",
    cases: [],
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

  it("looks at everything once more when a journey ends", async () => {
    scene.does.finish = async (journey) => {
      if (journey === 2) throw new Found([finding]);
    };
    const { discoveries } = await explore(plan({ shows: 1 }), scene.machine);
    expect(discoveries).toMatchObject([{ sequence: [trash, trash], startState: "empty" }]);
  });
  it("names the start in which something was found before the first step", async () => {
    scene.does.begin = async (journey) => {
      if (journey === 2) throw new Found([finding]);
    };
    const { discoveries } = await explore(plan(), scene.machine);
    expect(discoveries).toMatchObject([{ sequence: [], startState: "empty" }]);
  });
  it("keeps what it found when the browser does not close", async () => {
    scene.does.take = async () => {
      throw new Found([finding], ["page.reload: Timeout"], ["step 1: notice: Try again"]);
    };
    scene.does.close = async () => {
      throw new Error("The browser hangs");
    };
    const summary = summarize(await explore(plan(), scene.machine));
    expect(summary).toMatchObject({
      verdict: "discrepancy",
      discrepancies: [finding],
      besides: ["page.reload: Timeout"],
      said: ["step 1: notice: Try again"],
      unclosed: ["The browser hangs"],
    });
    expect([...scene.running]).toEqual(["browser"]);
  });
  it("gives no verdict when it leaves something running", async () => {
    scene.does.close = async () => {
      throw new Error("The browser hangs");
    };
    const { verdict, message } = summarize(await explore(plan(), scene.machine));
    expect(verdict).toBe("inconclusive");
    expect(message).toContain("The browser hangs");
  });

  describe("with something that the product still owes", () => {
    const wait: Step = { act: "await-printer", printer: "Voron" };
    const owing = () => {
      scene.does.owed = (steps) => (steps.some(({ act }) => act === wait.act) ? [] : [wait]);
    };
    it("waits for it at the end of each journey", async () => {
      owing();
      const run = await explore(plan(), scene.machine);
      for (const { steps: done } of scene.played) expect(done).toEqual([trash, trash, wait]);
      expect(run.unjudged).toEqual([]);
    });
    it("finds what never comes, with the steps that lead to it", async () => {
      owing();
      scene.does.take = async ({ act }) => {
        if (act === wait.act) throw new Found([finding]);
      };
      const { discoveries } = await explore(plan({ length: 1 }), scene.machine);
      expect(discoveries).toMatchObject([{ sequence: [trash, wait] }]);
    });
    it("does not wait for ever for what stays away", async () => {
      scene.does.owed = () => [wait];
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(run.unjudged).toEqual([{ journey: 1, what: "what await-printer is for" }]);
    });
    it("says what nobody waited for when the time was over", async () => {
      owing();
      scene.does.take = async () => new Promise((done) => void setTimeout(done, 60));
      const run = await explore(plan({ budget: 50, length: 1 }), scene.machine);
      const summary = summarize(run);
      expect(steps()).toEqual([1]);
      expect(summary.unjudged).toEqual([{ journey: 1, what: "what await-printer is for" }]);
      expect(summary.message).toContain("not judged: what await-printer is for in journey 1");
    });
    it("says what was left when an open case ended the journey", async () => {
      owing();
      scene.does.take = async () => {
        throw new Recognised("missing-1");
      };
      const { unjudged } = await explore(plan({ most: 1 }), scene.machine);
      expect(unjudged).toHaveLength(1);
    });
  });

  describe("with open cases", () => {
    const open: Case = {
      id: "missing-1",
      status: "open",
      class: "product",
      priority: "high",
      note: "",
      failure: "missing | Model: nothing that was changed | there → no",
      commit: "",
      changed: false,
      seed: 1,
      generator: { name: "seeded", version: "1" },
      startState: "stocked",
      sequence: [trash],
      minimal: [trash],
      discrepancies: [finding],
    };
    it("lets its journeys recognise them", async () => {
      const recognised: (string | undefined)[][] = [];
      scene.does.begin = async (_journey, { recognise }) =>
        void recognised.push(recognise([finding, other], [trash]));
      await explore(plan({ cases: [open], most: 1 }), scene.machine);
      expect(recognised).toEqual([["missing-1", undefined]]);
    });
    it("goes on with the next journey after one that such a case ended", async () => {
      scene.does.take = async (_step, journey) => {
        if (journey === 1) throw new Recognised("missing-1");
      };
      const run = await explore(plan({ cases: [open] }), scene.machine);
      expect(steps()).toEqual([1, 2, 2]);
      expect(summarize(run).verdict).toBe("nothing found");
    });
  });

  describe("in a directory for its results", () => {
    let out = "";
    beforeEach(() => {
      out = mkdtempSync(join(tmpdir(), "run-"));
      const { prepare } = scene.machine;
      scene.machine.prepare = async (home, ...rest) => {
        mkdirSync(home, { recursive: true });
        return prepare(home, ...rest);
      };
      scene.does.clean = async (home) => rmSync(home, { recursive: true });
    });
    afterEach(() => rmSync(out, { recursive: true, force: true }));
    it("leaves no directory of its installations", async () => {
      await exploreIn(out, plan(), scene.machine);
      expect(scene.played.length).toBe(3);
      expect(readdirSync(out)).toEqual([]);
    });
    it("keeps the directory of one that could not be removed", async () => {
      scene.does.clean = async (home) => {
        if (basename(home) === "two") throw new Error("two still runs");
        rmSync(home, { recursive: true });
      };
      const { unclosed } = await exploreIn(out, plan(), scene.machine);
      expect(unclosed).toEqual(["two still runs"]);
      const [place] = readdirSync(out);
      expect(readdirSync(join(out, place))).toContain("two");
    });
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
    it("keeps the first attempt when the second one agrees", async () => {
      silent(1);
      const summary = summarize(await explore(plan(), scene.machine));
      expect(summary.repeated).toEqual([
        {
          journey: 1,
          startState: "stocked",
          sequence: [trash],
          reason: "unsettled: 1 requests",
          ended: "agrees",
        },
      ]);
      expect(summary.verdict).toBe("nothing found");
      expect(summary.message).toContain("1 of 3 journeys gave no verdict at first");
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

  describe("with a page that never settles", () => {
    const hangs = (found: string): Finding => ({
      kind: "page-never-settles",
      subject: "page at /models/3",
      expected: "every request of the page ends",
      found,
    });
    const waits = "GET /api/v1/models/3 is not answered";
    const unsettled = (finds: (journey: number) => string | null) => {
      scene.does.take = async (_step, journey) => {
        const found = finds(journey);
        if (found !== null) throw new Unsettled("unsettled: 1 requests", hangs(found));
      };
    };
    it("finds it when the page does the same again", async () => {
      unsettled(() => waits);
      const summary = summarize(await explore(plan(), scene.machine));
      expect(summary).toMatchObject({
        verdict: "discrepancy",
        sequence: [trash],
        discrepancies: [{ kind: "page-never-settles", found: waits }],
      });
      expect(scene.played.length).toBe(2);
    });
    it("has no verdict when the page waits for something else then", async () => {
      unsettled((journey) => (journey === 1 ? waits : "GET /api/v1/tags is not answered"));
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(run).toMatchObject({ discoveries: [], inconclusive: ["unsettled: 1 requests"] });
    });
    it("has no verdict when only one of the two says what the page waits for", async () => {
      scene.does.take = async (_step, journey) => {
        if (journey === 1) throw new Unsettled("unsettled: 1 requests", hangs(waits));
        throw new Inconclusive("the installation is busy");
      };
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(run).toMatchObject({ discoveries: [], inconclusive: ["the installation is busy"] });
    });
    it("finds nothing when the page settles then", async () => {
      unsettled((journey) => (journey === 1 ? waits : null));
      const run = await explore(plan({ most: 1 }), scene.machine);
      expect(run).toMatchObject({ discoveries: [], inconclusive: [] });
    });
  });

  describe("that shows again what it found", () => {
    const fails = (...journeys: number[]) => {
      scene.does.take = async (_step, journey) => {
        if (journeys.includes(journey)) throw new Found([finding]);
      };
    };
    it("says how often it was met", async () => {
      fails(1, 3);
      const summary = summarize(await explore(plan({ shows: 2 }), scene.machine));
      expect(summary.shown).toEqual({ times: 1, of: 2 });
      expect(summary.message).toContain("shown again 1/2");
    });
    it("counts no other failure", async () => {
      scene.does.take = async (_step, journey) => {
        throw new Found([journey === 1 ? finding : other]);
      };
      const run = await explore(plan({ shows: 2 }), scene.machine);
      expect(run.discoveries[0].shown).toEqual({ times: 0, of: 2 });
    });
    it("counts no failure that comes before the last step", async () => {
      const taken = new Map<number, number>();
      scene.does.take = async (_step, journey) => {
        taken.set(journey, (taken.get(journey) ?? 0) + 1);
        if (journey > 1 || taken.get(journey) === 2) throw new Found([finding]);
      };
      const run = await explore(plan({ shows: 2, most: 2 }), scene.machine);
      expect(run.discoveries[0].sequence).toHaveLength(2);
      expect(run.discoveries[0].shown).toEqual({ times: 0, of: 2 });
    });
    it("does not count its actions", async () => {
      fails(1, 2, 3);
      const run = await explore(plan({ shows: 2 }), scene.machine);
      expect(run.tally.actions).toBe(1);
      expect(run.journeys).toBe(1);
    });
    it("plays nothing more when nothing was found", async () => {
      await explore(plan({ shows: 2 }), scene.machine);
      expect(scene.played.length).toBe(3);
    });
    it("stops when somebody stops the run", async () => {
      scene.does.take = async (_step, journey) => {
        if (journey === 2) cancelled.abort(new Error("Cancelled by SIGTERM"));
        throw new Found([finding]);
      };
      const run = await explore(plan({ shows: 2 }), scene.machine);
      expect(run.discoveries[0].shown).toEqual({ times: 0, of: 0 });
      expect(scene.played.length).toBe(2);
    });
  });

  describe("of a stored sequence", () => {
    const stored: Replay = {
      seed: 1,
      startState: "empty",
      sequence: [{ act: "reload" }, trash],
      discrepancies: [finding],
    };
    const answerOf = async (one: Replay) => {
      const generator = replayOf(one);
      const did = await explore(
        plan({ generator, most: 1, starts: [one.startState], homes: ["one"] }),
        scene.machine,
      );
      const { run, known } = replayed(one, did);
      const summary = summarize(run);
      return { ended: endOf(one, summary), known, summary, verdict: summary.verdict };
    };
    const replay = async (found: Finding[], changes: Partial<Replay> = {}) => {
      scene.does.take = async (step) => {
        if (step.act === "open-trash" && found.length) throw new Found(found);
      };
      return answerOf({ ...stored, ...changes });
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
    describe("that a known finding excuses", () => {
      const excusing = (excused: Omit<Excused, "by">) => {
        scene.does.begin = async (_journey, { tally }) =>
          void tally.excused.push({ ...excused, by: ["stale"] });
      };
      const { sequence } = stored;
      it("finds it again, by its name", async () => {
        excusing({ sequence, discrepancies: [finding] });
        const { ended, known, summary } = await answerOf(stored);
        expect({ ended, known }).toEqual({ ended: "found again", known: ["stale"] });
        expect(EXIT[summary.verdict]).toBe(1);
        expect(summary).toMatchObject({ sequence, discrepancies: [finding] });
      });
      it.each<{ what: string; excused: Omit<Excused, "by"> }>([
        { what: "another failure", excused: { sequence, discrepancies: [other] } },
        {
          what: "the same after other steps",
          excused: { sequence: [trash], discrepancies: [finding] },
        },
      ])("does not take $what for it", async ({ excused }) => {
        excusing(excused);
        const { ended, known, verdict } = await answerOf(stored);
        expect({ ended, known, verdict }).toEqual({
          ended: "not found",
          known: [],
          verdict: "nothing found",
        });
      });
      it("keeps what else was found", async () => {
        excusing({ sequence, discrepancies: [finding] });
        const { ended, summary } = await replay([other]);
        expect(ended).toBe("found again");
        expect(summary.discrepancies).toEqual([finding, other]);
      });
    });

    describe("that was found while the start was prepared", () => {
      const early: Replay = { ...stored, sequence: [] };
      it("finds it again", async () => {
        scene.does.begin = async () => {
          throw new Found([finding]);
        };
        const { ended, summary } = await answerOf(early);
        expect(ended).toBe("found again");
        expect(summary.message).toContain("while the start empty was prepared");
      });
      it("gives no verdict when the start is right this time", async () => {
        const { ended, verdict } = await answerOf(early);
        expect({ ended, verdict }).toEqual({ ended: "no verdict", verdict: "inconclusive" });
      });
      it("tells another one from it", async () => {
        scene.does.begin = async () => {
          throw new Found([other]);
        };
        expect((await answerOf(early)).ended).toBe("another one was found");
      });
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
  it.each<{ name: string; second: string; end: string }>([
    { name: "a failure when it waits for the same twice", second: "GET /a", end: "found" },
    { name: "no verdict when it waits for something else", second: "GET /b", end: "inconclusive" },
  ])("gives a page that never settles as $name", async ({ second, end }) => {
    scene.does.take = async (_step, journey) => {
      const found = `${journey === 1 ? "GET /a" : second} is not answered`;
      throw new Unsettled("unsettled: 1 requests", {
        kind: "page-never-settles",
        subject: "page at /",
        expected: "every request of the page ends",
        found,
      });
    };
    const player = await open(null);
    expect(await player.playNew(once)).toMatchObject({ end });
    expect(homes()).toEqual(["new-1", "new-1"]);
    await player.close();
  });
  it("gives no answer once somebody stopped it", async () => {
    scene.does.take = async () => stopped.abort(new Error("Cancelled by SIGTERM"));
    const player = await open("stocked");
    await expect(player.play(once)).rejects.toThrow("SIGTERM");
    await player.close();
    expect(running()).toEqual([]);
  });
  it("leaves no directory once it is closed", async () => {
    const player = await open("stocked");
    await player.playNew(once);
    await player.close();
    expect(readdirSync(out)).toEqual([]);
  });
  it("leaves no directory when the browser does not start", async () => {
    scene.does.launch = async () => {
      throw new Error("No browser");
    };
    await expect(open(null)).rejects.toThrow("No browser");
    expect(readdirSync(out)).toEqual([]);
  });
  describe("with an installation that it cannot remove", () => {
    beforeEach(() => {
      scene.does.clean = async (home) => {
        if (basename(home) === "new-1") throw new Error("new-1 still runs");
      };
    });
    it("gives what it found in it", async () => {
      scene.does.take = async () => {
        throw new Found([finding]);
      };
      const player = await open(null);
      expect(await player.playNew(once)).toMatchObject({ end: "found", discrepancies: [finding] });
    });
    it("tries once more when it is closed", async () => {
      const player = await open(null);
      await player.playNew(once);
      scene.does.clean = async () => undefined;
      await player.close();
      expect(running()).toEqual([]);
    });
    it("names it when it is closed", async () => {
      const player = await open(null);
      await player.playNew(once);
      await expect(player.close()).rejects.toThrow("new-1 still runs");
      expect(running()).toEqual(["new-1"]);
    });
  });
  it("leaves nothing behind when the first installation does not start", async () => {
    scene.machine.prepare = async () => {
      throw new Error("No space left");
    };
    await expect(open("stocked")).rejects.toThrow("No space left");
    expect(running()).toEqual([]);
  });
});
