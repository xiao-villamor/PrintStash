import type { Browser } from "@playwright/test";
import { isDeepStrictEqual } from "node:util";
import type { Installation } from "../harness/installation.ts";
import { observeTabs } from "../observer/installation-views.ts";
import type { Discrepancy, Stored } from "../observer/judge.ts";
import type { Special } from "../observer/observer.ts";
import { deletedIn, overtakingOf, type Colleague, type StartState } from "./colleague.ts";
import { covering, type Known } from "./known.ts";
import {
  intentOf,
  LOOKS,
  offersFor,
  outcomeOf,
  sharesTarget,
  stateOf,
  trialOf,
  type Offer,
  type Place,
  type Situation,
  type Step,
} from "./offers.ts";
import { fitted } from "./shorter.ts";
import { signInUser, type User } from "./user.ts";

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

/** The sequence asks for a step that its user could not do, so playing it again is no use. */
export class NotOffered extends Inconclusive {}

/** What journeys count, for a report that claims no more than was looked at. */
export type Tally = {
  actions: number;
  acts: Record<string, number>;
  trials: Record<string, number>;
  states: Set<string>;
  looked: Set<string>;
  known: Record<string, number>;
  judgedPage: number;
  judgedNoPage: number;
  checkMs: number[];
};

export const newTally = (): Tally => ({
  actions: 0,
  acts: {},
  trials: {},
  states: new Set(),
  looked: new Set(),
  known: {},
  judgedPage: 0,
  judgedNoPage: 0,
  checkMs: [],
});

const PATIENCE_BEHIND_MS = 15_000;
const LOADS = new Set<Step["act"]>(["reload", "sign-in-again", "open-tab"]);

/** The steps since the page was last loaded, which is also done after what a colleague did. */
export const recentOf = (steps: Step[]): Step[] =>
  steps.slice(
    Math.max(
      steps.findLastIndex(
        ({ act }, at) =>
          LOADS.has(act) || act === "colleague" || steps[at - 1]?.trouble === "overtaken",
      ),
      0,
    ),
  );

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

/** An installation that is ready for a journey: the colleague has stocked it. */
export type Scene = { installation: Installation; colleague: Colleague; start: StartState };

/** Who takes part in a journey. The observer is of the page that the user works in. */
export type Cast = {
  user: Omit<User, "page">;
  observer: Omit<Awaited<ReturnType<typeof observeTabs>>, "close">;
  colleague: Pick<Colleague, "act">;
};

type Notes = { known: Known[]; tally: Tally };

/**
 * One user in one new installation, watched by the observer.
 *
 * Ask for the offers, take one of the steps, and repeat. `take` throws `Found` or
 * `Inconclusive` when the journey is over. The product may refuse a change made from a page
 * that may be out of date, after a lost answer about the same thing or a change by somebody
 * else, but then it must tell the user. Such a change takes effect in full or not at all. A
 * step that was impossible beside a known finding is tried once more on the page loaded again.
 * After a look, a page is loaded again only for the first look of its kind in the run.
 */
export async function follow(
  { user, observer, colleague }: Cast,
  start: StartState,
  { known, tally }: Notes,
) {
  const steps: Step[] = [];
  let recent: Step[] = [];
  let lost: { step: Step; action: ReturnType<typeof observer.record> } | null = null;
  let situation: Situation;

  const survey = async (): Promise<Situation> => {
    const { world, stored } = observer.state();
    return {
      world,
      place: placeAt(user.address(), stored),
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
    const intent = intentOf(step);
    const unsure =
      user.isBehind() ||
      step.trouble === "overtaken" ||
      recent.slice(0, -1).some((one) => outcomeOf(one) === "lost" && sharesTarget(one, step));
    const doubtful = unsure && outcome === "done" && intent.do !== "look";
    const action = observer.record(intent, doubtful ? "doubtful" : outcome);
    lost = outcome === "lost" ? { step, action } : null;
  };

  const perform = async (step: Step): Promise<() => Promise<void>> => {
    const { world, stored } = observer.state();
    if (step.act === "colleague") {
      await colleague.act(step.step, stored);
      observer.record(intentOf(step), "done");
      lost = null;
      user.fallBehind();
      await refresh();
      return async () => undefined;
    }
    const overtaking = overtakingOf(step, world);
    const end = await user.act(step, async () => {
      if (!overtaking) return;
      await colleague.act(overtaking, stored);
      observer.record(intentOf(overtaking), "done");
    });
    record(step);
    return end;
  };

  const refresh = async () => {
    await user.reload();
    recent = [];
  };

  const judge = async (special: Special = {}): Promise<"agrees" | "excused"> => {
    const patience = user.isBehind() ? { patienceMs: PATIENCE_BEHIND_MS } : {};
    const verdict = await observer.check({ ...patience, ...special });
    if (verdict.verdict === "inconclusive")
      throw new Inconclusive(`${verdict.reason}: ${verdict.detail}`);
    user.caughtUp();
    tally.checkMs.push(verdict.ms);
    if (verdict.verdict === "agrees") {
      if (verdict.judged.some((name) => name.startsWith("page "))) tally.judgedPage += 1;
      else tally.judgedNoPage += 1;
      return "agrees";
    }
    tally.judgedPage += 1;
    const causes = verdict.discrepancies.map((one) => covering(known, one, recent));
    if (causes.includes(undefined)) throw new Found(verdict.discrepancies);
    for (const cause of causes) if (cause) tally.known[cause.id] = (tally.known[cause.id] ?? 0) + 1;
    await refresh();
    await judge();
    return "excused";
  };

  const specialOf = (step: Step): Special => {
    if (step.trouble === "overtaken") return { outdated: true };
    if (step.act === "colleague") return { reload: false };
    if (!LOOKS.has(step.act)) return {};
    const { page } = placeAt(user.address(), observer.state().stored);
    const look = `${step.act} ${page}`;
    const reload = !tally.looked.has(look);
    tally.looked.add(look);
    return { reload };
  };

  const attempt = async (step: Step): Promise<{ blocked: string | null; excused: boolean }> => {
    recent.push(step);
    let end: (() => Promise<void>) | null = null;
    let blocked: string | null = null;
    try {
      end = await perform(step);
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      blocked = error.message.replaceAll(/\s+/g, " ").slice(0, 400);
    }
    try {
      return { blocked, excused: (await judge(specialOf(step))) === "excused" };
    } finally {
      await end?.();
      if (step.trouble === "overtaken") await refresh();
    }
  };

  const impossible = (step: Step, found: string) => {
    const { pathname, search } = new URL(user.address());
    const subject = `${step.act} at ${pathname}${search}`;
    return new Found([
      { kind: "step-impossible", subject, expected: "the step can be done", found },
    ]);
  };

  const deleted = deletedIn(start);
  for (const step of deleted) {
    await colleague.act(step, observer.state().stored);
    observer.record(intentOf(step), "done");
  }
  if (deleted.length) {
    await refresh();
    await judge({ reload: false });
  }
  situation = await survey();
  return {
    steps,
    start,
    situation: () => situation,
    offers: (): Offer[] => offersFor(situation),
    take: async (step: Step): Promise<void> => {
      if (!isDeepStrictEqual(fitted(offersFor(situation), step), step))
        throw new NotOffered(`the user could not ${trialOf(step)} here`);
      steps.push(step);
      if (LOADS.has(step.act)) recent = [];
      tally.actions += 1;
      tally.acts[step.act] = (tally.acts[step.act] ?? 0) + 1;
      const trial = `${start}: ${trialOf(step)}`;
      tally.trials[trial] = (tally.trials[trial] ?? 0) + 1;
      let { blocked, excused } = await attempt(step);
      if (blocked !== null && excused) ({ blocked, excused } = await attempt(step));
      if (blocked !== null && excused)
        throw new Inconclusive(`a known finding was in the way twice: ${blocked}`);
      if (blocked !== null) throw impossible(step, blocked);
      situation = await survey();
      tally.states.add(stateOf(situation));
    },
  };
}

/** Begin a journey with a new user in a browser. */
export async function beginJourney(
  browser: Browser,
  { installation, colleague, start }: Scene,
  notes: Notes,
) {
  const context = await browser.newContext({
    baseURL: installation.origin,
    viewport: { width: 1920, height: 1080 },
    serviceWorkers: "block",
  });
  const leave = () => context.close().catch(() => undefined);
  try {
    const user = await signInUser(context, installation);
    const observer = await observeTabs(installation, user.page);
    const end = async () => {
      await observer.close().catch(() => undefined);
      await leave();
    };
    return { ...(await follow({ user, observer, colleague }, start, notes)), end };
  } catch (error) {
    await leave();
    throw error;
  }
}

export type Journey = Awaited<ReturnType<typeof beginJourney>>;
