import { isDeepStrictEqual } from "node:util";
import { publishableFindings } from "./corpus.ts";
import type { Generator } from "./generator.ts";
import type { Finding } from "./journey.ts";
import type { Step } from "./domains.ts";
import type { Replay, Run, summarize } from "./report.ts";
import { failuresOf } from "./same.ts";

/** How a replay ended, next to the discrepancy that was stored with its sequence. */
export type Ended =
  | "found again"
  | "not found"
  | "another one was found"
  | "none was stored"
  | "no verdict";

/** Do the steps of a stored sequence. One that is not possible any more ends it unjudged. */
export const replayOf = ({ sequence }: Replay): Generator => ({
  version: "replay",
  explore: ({ journey }) =>
    journey(async ({ take }) => {
      for (const step of sequence) await take(step);
    }),
});

function isAgain(
  { sequence, discrepancies: stored = [] }: Replay,
  met: { sequence: Step[]; discrepancies: Finding[] },
): boolean {
  if (!stored.length || !isDeepStrictEqual(met.sequence, sequence)) return false;
  const [gravest] = failuresOf(publishableFindings(stored), sequence);
  return failuresOf(publishableFindings(met.discrepancies), sequence).includes(gravest);
}

/** A run that repeated a stored journey, and the known findings that excused its discrepancy. */
export type Answer = { run: Run; known: string[] };

/**
 * What a replay says about the stored discrepancy, which a run that explores would not say.
 *
 * If it was met and excused as a known finding, it was found all the same, and `known` names what
 * excused it. Anything else that the run found stays beside it. A discrepancy that was met while
 * the start was prepared has no steps, so a replay that does not meet it did nothing to provoke
 * it. That is no verdict.
 */
export function replayed(stored: Replay, run: Run): Answer {
  const excused = run.tally.excused.find((one) => isAgain(stored, one));
  if (excused) {
    const { by, sequence, discrepancies } = excused;
    const [found] = run.discoveries;
    const discovery = {
      sequence,
      startState: stored.startState,
      discrepancies: [...discrepancies, ...(found?.discrepancies ?? [])],
      besides: found?.besides ?? [],
      said: found?.said ?? [],
      ms: found?.ms ?? Math.round(run.ms),
    };
    return { run: { ...run, discoveries: [discovery] }, known: by };
  }
  if (stored.sequence.length || !stored.discrepancies?.length || run.discoveries.length)
    return { run, known: [] };
  const reason = "it was found while the start was prepared, which this time went well";
  return { run: { ...run, inconclusive: [...run.inconclusive, reason] }, known: [] };
}

/**
 * Compare what a replay found with what was stored. It is found again only if the same steps
 * end in the same failure. The first finding is the gravest, so that one must be there.
 */
export function endOf(
  stored: Replay,
  run: Pick<ReturnType<typeof summarize>, "verdict" | "sequence" | "discrepancies">,
): Ended {
  if (!stored.discrepancies?.length) return "none was stored";
  if (run.verdict !== "discrepancy")
    return run.verdict === "inconclusive" ? "no verdict" : "not found";
  return isAgain(stored, run) ? "found again" : "another one was found";
}
