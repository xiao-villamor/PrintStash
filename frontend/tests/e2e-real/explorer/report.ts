import type { StartState } from "./act.ts";
import { STARTS } from "./colleague.ts";
import type { Finding, Tally } from "./journey.ts";
import type { Attempt } from "./scenes.ts";
import type { Step } from "./domains.ts";
import { LOOKS, TRIALS, WEIGHTS } from "./offers.ts";

/** How often a finding was met again, `of` as many times as its journey was done again. */
export type Shown = { times: number; of: number };

/**
 * A journey that ended in something new, and when it did. It has no steps if that was met while
 * its start was prepared. `besides` says what else went wrong at its end, and `shown` how often
 * it was met again before the run ended. `said` is what the pages told and were told, step by step.
 */
export type Discovery = {
  sequence: Step[];
  startState: StartState;
  discrepancies: Finding[];
  besides: string[];
  said: string[];
  ms: number;
  shown?: Shown;
};

/** The first attempt at a journey that had no verdict and was played again, and how that ended. */
export type Repeat = {
  journey: number;
  startState: StartState;
  sequence: Step[];
  reason: string;
  ended: Attempt["end"];
};

/** What the product still had to do when a journey ended, and nobody waited for. */
export type Unjudged = { journey: number; what: string };

/** What is needed to do a journey again, and what it ended in if that was stored. */
export type Replay = {
  seed: number;
  startState: StartState;
  sequence: Step[];
  discrepancies?: Finding[];
};

/**
 * What a run did. `inconclusive` says why each journey without a verdict ended, `repeated` holds
 * the journeys that had none at first, `unjudged` what was still to come, `stopped` says whether somebody ended the run and
 * `unclosed` what it could not end or remove.
 */
export type Run = {
  discoveries: Discovery[];
  inconclusive: string[];
  repeated: Repeat[];
  unjudged: Unjudged[];
  unclosed: string[];
  journeys: number;
  ms: number;
  tally: Tally;
  stopped: boolean;
};

export type Verdict = "discrepancy" | "inconclusive" | "nothing found";

/** The exit code of each verdict. */
export const EXIT = { "nothing found": 0, discrepancy: 1, inconclusive: 2 } satisfies Record<
  Verdict,
  number
>;

function verdictOf({ discoveries, inconclusive, unclosed, tally, stopped }: Run): Verdict {
  if (discoveries.length) return "discrepancy";
  const isSure = !stopped && !inconclusive.length && !unclosed.length && tally.judgedPage;
  return isSure ? "nothing found" : "inconclusive";
}

const shortestOf = ({ discoveries }: Run): Discovery | undefined =>
  discoveries.toSorted((a, b) => a.sequence.length - b.sequence.length)[0];

const times = (count: number) => (count === 1 ? "once" : `${count} times`);

function remarksOf({ journeys, repeated, unjudged, unclosed, tally }: Run): string[] {
  const met = [
    ...Object.entries(tally.known).map(([id, count]) => `the known finding ${id} ${times(count)}`),
    ...Object.entries(tally.cases).map(([id, count]) => `the open case ${id} ${times(count)}`),
  ];
  return [
    ...(met.length ? [`met ${met.join(", ")}`] : []),
    ...(repeated.length
      ? [
          `${repeated.length} of ${journeys} journeys gave no verdict at first and were played again`,
        ]
      : []),
    ...(unjudged.length
      ? [
          `not judged: ${unjudged.map(({ what, journey }) => `${what} in journey ${journey}`).join(", ")}`,
        ]
      : []),
    ...(unclosed.length ? [`not everything could be ended: ${unclosed.join(", ")}`] : []),
  ];
}

function claimOf(run: Run, verdict: Verdict): string {
  const { inconclusive, journeys, tally, stopped } = run;
  const { length: silent } = inconclusive;
  if (verdict === "discrepancy") {
    const found = shortestOf(run);
    const isEarly = found && !found.sequence.length;
    const again = found?.shown?.of ? `, shown again ${found.shown.times}/${found.shown.of}` : "";
    return `found after ${tally.actions} actions${isEarly ? `, while the start ${found.startState} was prepared` : ""}${again}`;
  }
  if (verdict === "nothing found") return `nothing found in ${tally.actions} actions`;
  const why = [
    ...(stopped ? ["the run was stopped"] : []),
    ...(silent ? [`${silent} of ${journeys} journeys gave none`] : []),
    ...(tally.judgedPage ? [] : ["no page was judged"]),
  ];
  return `no verdict after ${tally.actions} actions${why.length ? `: ${why.join(", ")}` : ""}`;
}

const median = (values: number[]) =>
  Math.round(values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0);

/**
 * What a run is allowed to claim.
 *
 * Finding nothing is said with the number of actions. It is no verdict at all when somebody
 * stopped the run, when no check judged a page, when something could not be ended or when any
 * journey ended without a verdict. The shortest discovery is reported, with the time to the
 * first. What was written down already and which journeys were played again is always said.
 */
export function summarize(run: Run) {
  const { discoveries, inconclusive, repeated, unjudged, unclosed, journeys, ms, tally } = run;
  const verdict = verdictOf(run);
  const [first] = discoveries;
  const shortest = shortestOf(run);
  const discrepancies = shortest?.discrepancies ?? [];
  const perMinute = (amount: number) => (ms ? Math.round((amount / ms) * 600_000) / 10 : 0);
  const looks = Object.entries(tally.acts)
    .filter(([act]) => LOOKS.has(act))
    .reduce((sum, [, times]) => sum + times, 0);
  const share = (part: number, whole: number) => (whole ? Math.round((part / whole) * 100) : 0);
  const trials = Object.keys(tally.trials).length;
  return {
    verdict,
    message: [claimOf(run, verdict), ...remarksOf(run)].join("; "),
    startState: shortest?.startState ?? null,
    sequence: shortest?.sequence ?? [],
    expected: discrepancies.map(({ subject, expected }) => `${subject}: ${expected}`),
    observed: discrepancies.map(({ kind, found }) => `${kind}: ${found}`),
    discrepancies,
    besides: shortest?.besides ?? [],
    said: shortest?.said ?? [],
    shown: shortest?.shown ?? null,
    msToDiscrepancy: first?.ms ?? null,
    firstLength: first?.sequence.length ?? null,
    ms: Math.round(ms),
    journeys,
    actions: tally.actions,
    journeysPerMinute: perMinute(journeys),
    actionsPerMinute: perMinute(tally.actions),
    inconclusive,
    repeated,
    unjudged,
    unclosed,
    known: tally.known,
    cases: tally.cases,
    excused: tally.excused,
    checks: {
      judgedPage: tally.judgedPage,
      judgedNoPage: tally.judgedNoPage,
      medianMs: median(tally.checkMs),
    },
    states: [...tally.states].toSorted(),
    acts: tally.acts,
    trials: tally.trials,
    trialsUsed: `${trials} of ${TRIALS.length * STARTS.length}`,
    looks: `${share(looks, tally.actions)} % of the actions`,
    actsUsed: `${Object.keys(tally.acts).length} of ${Object.keys(WEIGHTS).length}`,
  };
}
