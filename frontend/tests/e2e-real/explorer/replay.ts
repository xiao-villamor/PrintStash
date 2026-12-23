import type { Generator } from "./generator.ts";
import { Found, type Finding } from "./journey.ts";
import type { Step } from "./offers.ts";
import type { Replay } from "./report.ts";
import { sameEnd, shorten } from "./shorten.ts";

/** How a replay ended, next to the discrepancy that was stored with its sequence. */
export type Ended = "found again" | "not found" | "another one was found" | "none was stored";

/**
 * Play a stored sequence, and again with fewer steps if it should be `shorter`.
 *
 * `ended` compares what was found with what was stored. A sequence that ends in something else
 * than it did is reported and not shortened.
 */
export function replayOf({ sequence, discrepancies: stored = [] }: Replay, shorter: boolean) {
  let end: Finding[] | null = null;
  const generator: Generator = {
    version: "replay",
    counts: (found) => end === null || sameEnd(end, found),
    explore: async ({ journey, msLeft }) => {
      const failure = async (steps: Step[]): Promise<Finding[] | null> => {
        try {
          await journey(async ({ take }) => {
            for (const step of steps) await take(step);
          });
        } catch (error) {
          if (error instanceof Found) return error.discrepancies;
          throw error;
        }
        return null;
      };
      end = await failure(sequence);
      const wanted = end;
      if (!wanted || !shorter || (stored.length && !sameEnd(stored, wanted))) return;
      const fails = async (steps: Step[]) => {
        const found = await failure(steps);
        return found !== null && sameEnd(wanted, found);
      };
      await shorten(sequence, { fails, open: () => msLeft() > 0 });
    },
  };
  const ended = (): Ended => {
    if (!stored.length) return "none was stored";
    if (!end) return "not found";
    return sameEnd(stored, end) ? "found again" : "another one was found";
  };
  return { generator, ended };
}
