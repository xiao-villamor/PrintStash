import { STARTS, type StartState } from "./colleague.ts";
import type { Finding, Tally } from "./journey.ts";
import { LOOKS, TRIALS, WEIGHTS, type Step } from "./offers.ts";

/** A journey that ended in something new, and when it did. */
export type Discovery = {
  sequence: Step[];
  startState: StartState;
  discrepancies: Finding[];
  ms: number;
};

/** What is needed to do a journey again, and what it ended in if that was stored. */
export type Replay = {
  seed: number;
  startState: StartState;
  sequence: Step[];
  discrepancies?: Finding[];
};

/**
 * What a run did. `inconclusive` says why each journey without a verdict ended, and `stopped`
 * whether somebody ended the run.
 */
export type Run = {
  discoveries: Discovery[];
  inconclusive: string[];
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

function verdictOf({ discoveries, inconclusive, tally, stopped }: Run): Verdict {
  if (discoveries.length) return "discrepancy";
  return stopped || inconclusive.length || !tally.judgedPage ? "inconclusive" : "nothing found";
}

function messageOf({ inconclusive, journeys, tally, stopped }: Run, verdict: Verdict): string {
  const { length: silent } = inconclusive;
  if (verdict === "discrepancy") return `found after ${tally.actions} actions`;
  if (verdict === "nothing found") return `nothing found in ${tally.actions} actions`;
  const why = [
    ...(stopped ? ["the run was stopped"] : []),
    ...(silent ? [`${silent} of ${journeys} journeys gave none`] : []),
    ...(tally.judgedPage ? [] : ["no page was judged"]),
  ];
  return `no verdict after ${tally.actions} actions: ${why.join(", ")}`;
}

const median = (values: number[]) =>
  Math.round(values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0);

/**
 * What a run is allowed to claim.
 *
 * Finding nothing is said with the number of actions. It is no verdict at all when somebody
 * stopped the run, when no check judged a page or when any journey ended without a verdict. The
 * shortest discovery is reported, with the time to the first.
 */
export function summarize(run: Run) {
  const { discoveries, inconclusive, journeys, ms, tally } = run;
  const verdict = verdictOf(run);
  const [first] = discoveries;
  const [shortest] = discoveries.toSorted((a, b) => a.sequence.length - b.sequence.length);
  const discrepancies = shortest?.discrepancies ?? [];
  const perMinute = (amount: number) => (ms ? Math.round((amount / ms) * 600_000) / 10 : 0);
  const looks = Object.entries(tally.acts)
    .filter(([act]) => LOOKS.has(act))
    .reduce((sum, [, times]) => sum + times, 0);
  const share = (part: number, whole: number) => (whole ? Math.round((part / whole) * 100) : 0);
  const trials = Object.keys(tally.trials).length;
  return {
    verdict,
    message: messageOf(run, verdict),
    startState: shortest?.startState ?? null,
    sequence: shortest?.sequence ?? [],
    expected: discrepancies.map(({ subject, expected }) => `${subject}: ${expected}`),
    observed: discrepancies.map(({ kind, found }) => `${kind}: ${found}`),
    discrepancies,
    msToDiscrepancy: first?.ms ?? null,
    firstLength: first?.sequence.length ?? null,
    ms: Math.round(ms),
    journeys,
    actions: tally.actions,
    journeysPerMinute: perMinute(journeys),
    actionsPerMinute: perMinute(tally.actions),
    inconclusive,
    known: tally.known,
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
