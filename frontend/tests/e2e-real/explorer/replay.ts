import { isDeepStrictEqual } from "node:util";
import { publishableFindings } from "./corpus.ts";
import type { Generator } from "./generator.ts";
import type { Replay, summarize } from "./report.ts";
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

/**
 * Compare what a replay found with what was stored. It is found again only if the same steps
 * end in the same failure. The first finding is the gravest, so that one must be there.
 */
export function endOf(
  { sequence, discrepancies: stored = [] }: Replay,
  run: Pick<ReturnType<typeof summarize>, "verdict" | "sequence" | "discrepancies">,
): Ended {
  if (!stored.length) return "none was stored";
  if (run.verdict !== "discrepancy")
    return run.verdict === "inconclusive" ? "no verdict" : "not found";
  const [gravest] = failuresOf(publishableFindings(stored), sequence);
  const found = failuresOf(publishableFindings(run.discrepancies), run.sequence);
  const again = isDeepStrictEqual(run.sequence, sequence) && found.includes(gravest);
  return again ? "found again" : "another one was found";
}
