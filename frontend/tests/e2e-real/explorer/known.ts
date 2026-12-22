import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { Discrepancy, Kind } from "../observer/judge.ts";
import type { Act, Bare, Step, Trouble } from "./offers.ts";

/**
 * A defect of the product that is written down already, so that a journey goes on after it.
 *
 * It covers a discrepancy only if everything matches: the kind, the subject, and a step since
 * the page was last loaded that is named in `after` and whose own words are what differs.
 */
export type Known = {
  id: string;
  reason: string;
  kind: Kind;
  subject: string;
  after: { act: Act; trouble?: Trouble }[];
};

/** The findings written down beside this file. */
export const knownFindings = (): Known[] =>
  JSON.parse(readFileSync(join(import.meta.dirname, "known-findings.json"), "utf8"));

const wordsOf = (step: Bare): string[] =>
  Object.entries(step)
    .filter(([key]) => key !== "act")
    .flatMap(([, value]) => value)
    .filter((value) => String(value) === value)
    .flatMap((value) => [value, value.slice(value.lastIndexOf("/") + 1)]);

function explains({ after }: Known, step: Step, { expected, found }: Discrepancy): boolean {
  const { trouble, ...done } = step;
  const own = done.act === "repeat" ? done.step : done;
  const caused = after.some(
    (cause) => cause.act === own.act && (!cause.trouble || cause.trouble === trouble),
  );
  return caused && wordsOf(own).some((word) => expected.includes(word) !== found.includes(word));
}

/** The finding that covers a discrepancy, given the steps since the page was last loaded. */
export function covering(
  findings: Known[],
  discrepancy: Discrepancy,
  recent: Step[],
): Known | undefined {
  return findings.find(
    (known) =>
      known.kind === discrepancy.kind &&
      new RegExp(known.subject).test(discrepancy.subject) &&
      recent.some((step) => explains(known, step, discrepancy)),
  );
}
