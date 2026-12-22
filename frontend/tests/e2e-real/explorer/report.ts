import type { Finding, StartState, Tally } from "./journey.ts";
import { WEIGHTS, type Step } from "./offers.ts";

/** A journey that ended in something new, and when it did. */
export type Discovery = { sequence: Step[]; discrepancies: Finding[]; ms: number };

/** What is needed to do a journey again. */
export type Replay = { seed: number; startState: StartState; sequence: Step[] };

/** What a run did. `inconclusive` says why each journey without a verdict ended. */
export type Run = {
  discoveries: Discovery[];
  inconclusive: string[];
  journeys: number;
  ms: number;
  tally: Tally;
};

export type Verdict = "discrepancy" | "inconclusive" | "nothing found";

/** The exit code of each verdict. */
export const EXIT = { "nothing found": 0, discrepancy: 1, inconclusive: 2 } satisfies Record<
  Verdict,
  number
>;

const TOLERATED_INCONCLUSIVE = 0.2;

function verdictOf({ discoveries, inconclusive, journeys, tally }: Run): Verdict {
  if (discoveries.length) return "discrepancy";
  const doubtful = inconclusive.length > journeys * TOLERATED_INCONCLUSIVE;
  return doubtful || !tally.judgedPage ? "inconclusive" : "nothing found";
}

const median = (values: number[]) =>
  Math.round(values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0);

/**
 * What a run is allowed to claim.
 *
 * Finding nothing is said with the number of actions, and is no verdict at all when no check
 * judged a page or when more than a fifth of the journeys ended without one. The shortest
 * discovery is reported, with the time to the first.
 */
export function summarize(run: Run) {
  const { discoveries, inconclusive, journeys, ms, tally } = run;
  const verdict = verdictOf(run);
  const [first] = discoveries;
  const [shortest] = discoveries.toSorted((a, b) => a.sequence.length - b.sequence.length);
  const discrepancies = shortest?.discrepancies ?? [];
  const perMinute = (amount: number) => (ms ? Math.round((amount / ms) * 600_000) / 10 : 0);
  const message = {
    discrepancy: `found after ${tally.actions} actions`,
    inconclusive: `no verdict after ${tally.actions} actions: ${inconclusive.length} of ${journeys} journeys were inconclusive`,
    "nothing found": `nothing found in ${tally.actions} actions`,
  }[verdict];
  return {
    verdict,
    message,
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
    actsUsed: `${Object.keys(tally.acts).length} of ${Object.keys(WEIGHTS).length}`,
  };
}
