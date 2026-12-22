import type { Browser } from "@playwright/test";
import type { Installation } from "../harness/installation.ts";
import { session } from "../harness/journey.ts";
import { observeTabs } from "../observer/installation-views.ts";
import type { Discrepancy, Stored } from "../observer/judge.ts";
import { covering, type Known } from "./known.ts";
import {
  contentOf,
  intentOf,
  offersFor,
  outcomeOf,
  stateOf,
  type Offer,
  type Place,
  type Situation,
  type Step,
} from "./offers.ts";
import { signInUser } from "./user.ts";

/** What the Library holds when a journey begins. */
export type StartState = "empty" | "stocked";

/** What the observer reports, or a step that the page did not let its user do. */
export type Finding = Omit<Discrepancy, "kind"> & { kind: Discrepancy["kind"] | "step-impossible" };

/** The journey met something it cannot explain with a known finding. */
export class Found extends Error {
  readonly discrepancies: Finding[];
  constructor(discrepancies: Finding[]) {
    super(discrepancies.map(({ kind, subject }) => `${kind}: ${subject}`).join("; "));
    this.discrepancies = discrepancies;
  }
}

/** The journey cannot go on, for a reason that says nothing about the product. */
export class Inconclusive extends Error {}

/** What journeys count, for a report that claims no more than was looked at. */
export type Tally = {
  actions: number;
  acts: Record<string, number>;
  states: Set<string>;
  known: Record<string, number>;
  judgedPage: number;
  judgedNoPage: number;
  checkMs: number[];
};

export const newTally = (): Tally => ({
  actions: 0,
  acts: {},
  states: new Set(),
  known: {},
  judgedPage: 0,
  judgedNoPage: 0,
  checkMs: [],
});

const PATIENCE_BEHIND_MS = 15_000;
const LOADS = new Set<Step["act"]>(["reload", "sign-in-again", "open-tab"]);

async function stock(installation: Installation) {
  const { admin } = installation;
  if (!admin) throw new Error("Missing administrator");
  const owner = await session(installation, admin);
  for (const name of ["tools", "spares"]) await owner.send("collections", { name });
  const models = [
    ["anvil", ""],
    ["clamp", "tools"],
    ["wedge", "spares"],
  ];
  const jobs = models.map(async ([name, collection]) => {
    const form = new FormData();
    form.set("file", new Blob([new Uint8Array(contentOf(`${name}.gcode`))]), `${name}.gcode`);
    form.set("model_name", name);
    if (collection) form.set("collection", collection);
    return owner.finished(await owner.send("ingest/orca", form));
  });
  await Promise.all(jobs);
}

function placeAt(address: string, { models, collections }: Stored): Place {
  const { pathname, searchParams } = new URL(address);
  const id = /^\/models\/(\d+)$/.exec(pathname)?.[1];
  const model = models.find((entry) => String(entry.id) === id);
  if (model) return { page: "model", model: model.name };
  if (pathname === "/settings" && searchParams.get("section") === "trash") return { page: "trash" };
  if (pathname !== "/") return { page: "elsewhere" };
  const asked = searchParams.get("c");
  const collection = collections.find((entry) => entry.address === asked);
  if (asked !== null && !collection) return { page: "elsewhere" };
  const filtered = searchParams.get("favorites") === "true" || searchParams.has("q");
  return { page: "library", collection: collection?.path ?? null, filtered };
}

/**
 * One user in one new installation, watched by the observer.
 *
 * Ask for the offers, take one of the steps, and repeat. `take` throws `Found` or
 * `Inconclusive` when the journey is over. The product may refuse a change made from a page
 * that is out of date, after a lost answer or a change in another tab. Such a change may take
 * effect in full or not at all.
 */
export async function beginJourney(
  browser: Browser,
  installation: Installation,
  { start, known, tally }: { start: StartState; known: Known[]; tally: Tally },
) {
  if (start === "stocked") await stock(installation);
  const context = await browser.newContext({
    baseURL: installation.origin,
    viewport: { width: 1920, height: 1080 },
    serviceWorkers: "block",
  });
  const user = await signInUser(context, installation);
  const observer = await observeTabs(installation, user.page);
  const steps: Step[] = [];
  let recent: Step[] = [];
  let lost: { step: Step; action: ReturnType<typeof observer.record> } | null = null;
  let situation: Situation;

  const survey = async (): Promise<Situation> => {
    const { world, stored } = observer.state();
    return {
      world,
      place: placeAt(user.page().url(), stored),
      tabs: user.tabs(),
      ...(await user.history()),
      serial: steps.length + 1,
      lost: lost?.step ?? null,
    };
  };

  const record = (step: Step) => {
    if (step.act === "repeat" && lost) {
      observer.retry(lost.action, "done");
      lost = null;
      return;
    }
    const outcome = outcomeOf(step);
    const stale = user.isBehind() || recent.slice(0, -1).some((one) => outcomeOf(one) === "lost");
    const intent = intentOf(step);
    const either = stale && outcome === "done" && intent.do !== "look";
    const action = observer.record(intent, either ? "lost" : outcome);
    lost = outcome === "lost" ? { step, action } : null;
  };

  const judge = async (blocked: string | null) => {
    const verdict = await observer.check(user.isBehind() ? { patienceMs: PATIENCE_BEHIND_MS } : {});
    if (verdict.verdict === "inconclusive")
      throw new Inconclusive(`${verdict.reason}: ${verdict.detail}`);
    user.caughtUp();
    tally.checkMs.push(verdict.ms);
    if (verdict.verdict === "agrees") {
      if (verdict.judged.some((name) => name.startsWith("page "))) tally.judgedPage += 1;
      else tally.judgedNoPage += 1;
      if (blocked === null) return;
      const [found, expected] = [blocked, "the step can be done"];
      const { pathname, search } = new URL(user.page().url());
      const place = pathname + search;
      throw new Found([
        { kind: "step-impossible", subject: `${steps.at(-1)?.act} at ${place}`, expected, found },
      ]);
    }
    tally.judgedPage += 1;
    const causes = verdict.discrepancies.map((one) => covering(known, one, recent));
    if (causes.includes(undefined)) throw new Found(verdict.discrepancies);
    for (const cause of causes) if (cause) tally.known[cause.id] = (tally.known[cause.id] ?? 0) + 1;
    await user.page().reload();
    recent = [];
    await judge(null);
  };

  situation = await survey();
  return {
    steps,
    offers: (): Offer[] => offersFor(situation),
    take: async (step: Step): Promise<void> => {
      steps.push(step);
      if (LOADS.has(step.act)) recent = [];
      recent.push(step);
      tally.actions += 1;
      tally.acts[step.act] = (tally.acts[step.act] ?? 0) + 1;
      let end: (() => Promise<void>) | null = null;
      let blocked: string | null = null;
      try {
        end = await user.act(step);
        record(step);
      } catch (error) {
        if (!(error instanceof Error)) throw error;
        blocked = error.message.replaceAll(/\s+/g, " ").slice(0, 400);
        lost = null;
      }
      try {
        await judge(blocked);
      } finally {
        await end?.();
      }
      situation = await survey();
      tally.states.add(stateOf(situation));
    },
    end: async () => {
      await observer.close().catch(() => undefined);
      await context.close().catch(() => undefined);
    },
  };
}

export type Journey = Awaited<ReturnType<typeof beginJourney>>;
