import type { Browser } from "@playwright/test";
import { isDeepStrictEqual } from "node:util";
import { failuresAmong } from "./closing.ts";
import type { Bench } from "../harness/bench.ts";
import type { Installation } from "../harness/installation.ts";
import { observeTabs } from "../observer/installation-views.ts";
import type { Discrepancy } from "../observer/judge.ts";
import { withinReach, worldFor } from "../observer/people.ts";
import type { Special } from "../observer/observer.ts";
import type { Owed, StartState } from "./act.ts";
import { barringOf, deletedIn, givenIn, overtakingOf, type Colleague } from "./colleague.ts";
import { actOf, DOMAINS, type Situation, type Step } from "./domains.ts";
import { covering, type Known } from "./known.ts";
import {
  intentOf,
  isLook,
  offersFor,
  outcomeOf,
  placeAt,
  sharesTarget,
  stateOf,
  trialOf,
  type Offer,
} from "./offers.ts";
import { fitted } from "./shorter.ts";
import { Prevented } from "./controls.ts";
import { signInUser, type User } from "./user.ts";

/**
 * What the observer reports, a step that the page did not let its user do, or a page that never
 * settled after one.
 */
export type Finding = Omit<Discrepancy, "kind"> & {
  kind: Discrepancy["kind"] | "step-impossible" | "page-never-settles";
};

/**
 * The journey met something that is not written down. `besides` says what else went wrong in the
 * same step, such as a page that could not be loaded again after it. `said` is what the pages told
 * and were told, with the step it was in: a finding that does not repeat has no other witness.
 */
export class Found extends Error {
  readonly discrepancies: Finding[];
  readonly besides: string[];
  readonly said: string[];
  constructor(discrepancies: Finding[], besides: string[] = [], said: string[] = []) {
    super(discrepancies.map(({ kind, subject }) => `${kind}: ${subject}`).join("; "));
    this.discrepancies = discrepancies;
    this.besides = besides;
    this.said = said;
  }
}

/** The journey met an open case that a loaded page does not get rid of, so it ends there. */
export class Recognised extends Error {}

/** The journey cannot go on, for a reason that says nothing about the product. */
export class Inconclusive extends Error {}

/** The page did not settle, and not because of the installation. Once may still be chance. */
export class Unsettled extends Inconclusive {
  readonly finding: Finding;
  constructor(reason: string, finding: Finding) {
    super(reason);
    this.finding = finding;
  }
}

/** The sequence asks for a step that its user could not do, so playing it again is no use. */
export class NotOffered extends Inconclusive {}

/** Something that is written down already, met at the end of `sequence`. `by` says where. */
export type Excused = { by: string[]; sequence: Step[]; discrepancies: Finding[] };

/** For each of some findings, the open case of the corpus that holds it. */
export type Recognise = (findings: Finding[], steps: Step[]) => (string | undefined)[];

/**
 * What journeys count, for a report that claims no more than was looked at. `known` and `cases`
 * say how often each known finding and each open case was met, and `excused` where.
 */
export type Tally = {
  actions: number;
  acts: Record<string, number>;
  trials: Record<string, number>;
  states: Set<string>;
  looked: Set<string>;
  known: Record<string, number>;
  cases: Record<string, number>;
  excused: Excused[];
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
  cases: {},
  excused: [],
  judgedPage: 0,
  judgedNoPage: 0,
  checkMs: [],
});

const PATIENCE_BEHIND_MS = 15_000;
const LOADS = new Set<Step["act"]>(["reload", "sign-in-again", "come-in", "open-tab"]);

const isOvertaken = ({ trouble }: Step) => trouble === "overtaken" || trouble === "barred";

/** The steps since the page was last loaded, which is also done after what a colleague did. */
export const recentOf = (steps: Step[]): Step[] =>
  steps.slice(
    Math.max(
      steps.findLastIndex(
        ({ act }, at) =>
          LOADS.has(act) || act === "colleague" || (at > 0 && isOvertaken(steps[at - 1])),
      ),
      0,
    ),
  );

/** An installation that is ready for a journey: the colleague has stocked it. */
export type Scene = {
  installation: Installation;
  bench: Bench;
  colleague: Colleague;
  start: StartState;
};

/** Who takes part in a journey. The observer is of the page that the user works in. */
export type Cast = {
  user: Omit<User, "page">;
  observer: Omit<Awaited<ReturnType<typeof observeTabs>>, "close">;
  colleague: Pick<Colleague, "act">;
};

/** What a journey goes on after, and where it counts what it did. */
export type Notes = { known: Known[]; recognise: Recognise; tally: Tally };

const MAX_MESSAGE = 400;
const MAX_SAID = 60;
const COVERED = /<(?:(?! - ).)*? intercepts pointer events/;

function shortened(message: string): string {
  const text = message.replaceAll(/\s+/g, " ");
  const [start, rest] = [text.slice(0, MAX_MESSAGE), text.slice(MAX_MESSAGE)];
  const [cover] = COVERED.exec(rest) ?? [];
  return cover ? `${start} … ${cover}` : start;
}

/**
 * One user in one new installation, watched by the observer.
 *
 * Ask for the offers, take one of the steps, and repeat. `take` throws `Found` or
 * `Inconclusive` when the journey is over. The product may refuse a change made from a page
 * that may be out of date, after a lost answer about the same thing or a change by somebody
 * else, but then it must tell the user. Such a change takes effect in full or not at all. A
 * step that was impossible beside a known finding is tried once more on the page loaded again.
 * After a look, a page is loaded again only for the first look of its kind in the run.
 *
 * The journey also goes on after an open case of the corpus. If it is still there once the page
 * is loaded again, the journey ends with `Recognised`. A finding that changes without its user is
 * known only until then: if a loaded page shows it, it is another one, unless the printers moved
 * meanwhile. The checks do not read the bytes of a file again, so `finish` reads everything once
 * more at the end. `owed` is what the product must still do, and the steps that wait for it.
 */
export async function follow(
  { user, observer, colleague }: Cast,
  start: StartState,
  { known, recognise, tally }: Notes,
) {
  const steps: Step[] = [];
  let recent: Step[] = [];
  let lost: { step: Step; action: ReturnType<typeof observer.record> } | null = null;
  let situation: Situation;
  const before: number[] = [];

  const said = (): string[] =>
    observer
      .said()
      .map((text, at) => `step ${before.findLastIndex((count) => count <= at) + 1}: ${text}`)
      .slice(-MAX_SAID);

  const survey = async (): Promise<Situation> => {
    const { world: whole, stored } = observer.state();
    return {
      world: worldFor(whole),
      whole,
      place: placeAt(user.address(), withinReach(stored, whole.person ?? null)),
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
    if (user.wasWithheld()) {
      observer.record({ do: "look" }, "done");
      lost = null;
      return;
    }
    const outcome = outcomeOf(step);
    const intent = intentOf(step);
    const unsure =
      user.isBehind() ||
      isOvertaken(step) ||
      recent.slice(0, -1).some((one) => outcomeOf(one) === "lost" && sharesTarget(one, step));
    const doubtful = unsure && outcome === "done" && !isLook(step);
    const action = observer.record(intent, doubtful ? "doubtful" : outcome);
    lost = outcome === "lost" ? { step, action } : null;
  };

  const perform = async (step: Step): Promise<() => Promise<void>> => {
    const { world, stored } = observer.state();
    if (step.act === "colleague") {
      await colleague.act(step.step, stored);
      observer.record(intentOf(step), outcomeOf(step), "colleague");
      lost = null;
      user.fallBehind();
      if (!isLive(step)) await refresh();
      return async () => undefined;
    }
    const isBarred = step.trouble === "barred" && !("step" in step);
    const overtaking = isBarred ? barringOf(step, world) : overtakingOf(step, world);
    const end = await user
      .act(step, async () => {
        if (!overtaking) return;
        await colleague.act(overtaking, stored);
        observer.record(intentOf(overtaking), "done", "colleague");
      })
      .catch((error: Error) => {
        if (error instanceof Prevented) return null;
        throw error;
      });
    if (!end) {
      lost = null;
      return async () => undefined;
    }
    record(step);
    return end;
  };

  const isLive = (step: Step) => {
    const act = step.act === "colleague" ? actOf(step.step) : null;
    return act?.does === "change" && act.isLive === true;
  };

  const refresh = async () => {
    await user.reload();
    recent = [];
  };

  type Source = { among: "known" | "cases"; id: string };

  const sourcesOf = (findings: Finding[], covered: (Known | undefined)[] = []): Source[] | null => {
    const cases = recognise(findings, steps);
    const sources = findings.flatMap((_one, at): Source[] => {
      const cause = covered[at];
      if (cause) return [{ among: "known", id: cause.id }];
      const id = cases[at];
      return id === undefined ? [] : [{ among: "cases", id }];
    });
    return sources.length === findings.length ? sources : null;
  };

  const excuse = (sources: Source[], discrepancies: Finding[]) => {
    const by = new Map(sources.map(({ among, id }) => [id, tally[among]]));
    for (const [id, times] of by) times[id] = (times[id] ?? 0) + 1;
    tally.excused.push({ by: [...by.keys()], sequence: [...steps], discrepancies });
  };

  const printers = () =>
    observer.state().stored.workshop?.machines.map(({ status, does }) => [status, does]);

  const judge = async (
    special: Special = {},
    before: { printers: ReturnType<typeof printers> } | null = null,
  ): Promise<"agrees" | "excused"> => {
    const patience = user.isBehind() ? { patienceMs: PATIENCE_BEHIND_MS } : {};
    const asked: Special = { ...patience, ...special };
    const lasting = known.filter(({ after }) => after === null);
    if (lasting.length && !before)
      asked.isLasting = (found) => found.every((one) => covering(lasting, one, recent));
    const verdict = await observer.check(asked);
    if (verdict.verdict === "inconclusive") {
      const reason = `${verdict.reason}: ${verdict.detail}`;
      if (verdict.unended === null) throw new Inconclusive(reason);
      const { pathname, search } = new URL(user.address());
      throw new Unsettled(reason, {
        kind: "page-never-settles",
        subject: `page at ${pathname}${search}`,
        expected: "every request of the page ends",
        found: verdict.unended,
      });
    }
    user.caughtUp();
    tally.checkMs.push(verdict.ms);
    if (verdict.verdict === "agrees") {
      if (verdict.judged.some((name) => name.startsWith("page "))) tally.judgedPage += 1;
      else tally.judgedNoPage += 1;
      return "agrees";
    }
    tally.judgedPage += 1;
    const { discrepancies } = verdict;
    const isSame = before !== null && isDeepStrictEqual(before.printers, printers());
    const applying = known.filter(({ after }) =>
      after === "start" ? !steps.length : after !== null || !isSame,
    );
    const covered = discrepancies.map((one) => covering(applying, one, recent));
    const sources = sourcesOf(discrepancies, covered);
    if (!sources) throw new Found(discrepancies, [], said());
    const isLate = before !== null && covered.every((one) => one?.after === null);
    if (before && !isLate)
      throw new Recognised("an open case is still there on the page loaded again");
    excuse(sources, discrepancies);
    const seen = { printers: printers() };
    await refresh();
    await judge({}, seen);
    return "excused";
  };

  const specialOf = (step: Step): Special => {
    if (isOvertaken(step)) return { outdated: true };
    if (step.act === "colleague") return { reload: false };
    const act = "step" in step ? null : actOf(step);
    const isApart = act?.does === "change" && act.isApart;
    if (!isLook(step) && !isApart) return {};
    const own = isApart && act.withinMs ? { withinMs: act.withinMs } : {};
    const { world, stored } = observer.state();
    const { page } = placeAt(user.address(), withinReach(stored, world.person ?? null));
    const look = `${step.act} ${page}`;
    const reload = !tally.looked.has(look);
    tally.looked.add(look);
    return { reload, ...own };
  };

  type Attempted = { blocked: string | null; excused: boolean; besides: string[] };

  const attempt = async (step: Step): Promise<Attempted> => {
    recent.push(step);
    let end: (() => Promise<void>) | null = null;
    let blocked: string | null = null;
    try {
      end = await perform(step);
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      blocked = shortened(error.message);
    }
    let excused = false;
    let failure: Error | null = null;
    try {
      excused = (await judge(specialOf(step))) === "excused";
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      failure = error;
    }
    const besides = await failuresAmong([
      async () => end?.(),
      async () => (isOvertaken(step) ? refresh() : undefined),
    ]);
    if (failure instanceof Found)
      throw new Found(
        failure.discrepancies,
        [...(blocked ? [blocked] : []), ...besides],
        failure.said,
      );
    if (failure) throw failure;
    if (besides.length && (blocked === null || excused)) throw new Error(besides.join("; "));
    return { blocked, excused, besides };
  };

  const impossible = (step: Step, found: string, besides: string[]) => {
    const { pathname, search } = new URL(user.address());
    const subject = `${step.act} at ${pathname}${search}`;
    const finding: Finding = {
      kind: "step-impossible",
      subject,
      expected: "the step can be done",
      found,
    };
    const sources = sourcesOf([finding]);
    if (!sources) return new Found([finding], besides, said());
    excuse(sources, [finding]);
    return new Recognised("a step is impossible because of an open case");
  };

  const deleted = deletedIn(start);
  for (const step of deleted) {
    await colleague.act(step, observer.state().stored);
    observer.record(intentOf(step), "done", "colleague");
  }
  const given = givenIn(start);
  for (const intent of given) observer.record(intent, "done", "colleague");
  if (deleted.length) await refresh();
  if (deleted.length || given.length) await judge({ reload: false });
  situation = await survey();
  return {
    steps,
    start,
    situation: () => situation,
    offers: (): Offer[] => offersFor(situation),
    owed: (): Owed<Step>[] => DOMAINS.flatMap((domain) => domain.owes(situation)),
    finish: async (): Promise<void> => {
      await judge({ reload: false, quick: false });
    },
    take: async (step: Step): Promise<void> => {
      if (!isDeepStrictEqual(fitted(offersFor(situation), step), step))
        throw new NotOffered(`the user could not ${trialOf(step)} here`);
      steps.push(step);
      before.push(observer.said().length);
      if (LOADS.has(step.act)) recent = [];
      tally.actions += 1;
      tally.acts[step.act] = (tally.acts[step.act] ?? 0) + 1;
      const trial = `${start}: ${trialOf(step)}`;
      tally.trials[trial] = (tally.trials[trial] ?? 0) + 1;
      let { blocked, excused, besides } = await attempt(step);
      if (blocked !== null && excused) ({ blocked, excused, besides } = await attempt(step));
      if (blocked !== null && excused)
        throw new Inconclusive(`a known finding was in the way twice: ${blocked}`);
      if (blocked !== null) throw impossible(step, blocked, besides);
      situation = await survey();
      tally.states.add(stateOf(situation));
    },
  };
}

/** Begin a journey with a new user in a browser. */
export async function beginJourney(
  browser: Browser,
  { installation, bench, colleague, start }: Scene,
  notes: Notes,
) {
  const context = await browser.newContext({
    baseURL: installation.origin,
    viewport: { width: 1920, height: 1080 },
    serviceWorkers: "block",
  });
  const leave = () => context.close().catch(() => undefined);
  try {
    const { people } = colleague;
    const user = await signInUser(context, installation, { people, bench });
    const observer = await observeTabs(installation, user.page, { people, quick: true });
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
