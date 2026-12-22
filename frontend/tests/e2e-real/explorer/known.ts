import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { Discrepancy, Kind } from "../observer/judge.ts";
import { doneBy, type Act, type Step, type Trouble } from "./offers.ts";
import { entriesOf, LISTS, wordsOf } from "./same.ts";

/**
 * A defect of the product that is written down already, so that a journey goes on after it.
 *
 * It covers a discrepancy only if everything matches: the kind, the subject, and a step since
 * the page was last loaded that is named in `after` and whose own words are what differs. In a
 * list, such as the sidebar's tree, nothing else may differ.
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

const isNamed = ({ after }: Known, step: Step): boolean =>
  after.some(
    ({ act, trouble }) => act === doneBy(step).act && (!trouble || trouble === step.trouble),
  );

function explain(causes: Step[], { subject, expected, found }: Discrepancy): boolean {
  const values = causes
    .map(doneBy)
    .flatMap((step) => (step.act === "favorite" ? [String(step.on)] : []));
  const words = [...wordsOf(causes), ...values];
  if (!words.some((word) => expected.includes(word) !== found.includes(word))) return false;
  if (!LISTS.has(subject.split(" at /")[0])) return true;
  const others = (list: string) => entriesOf(list, words).filter((entry) => !words.includes(entry));
  return others(expected).join() === others(found).join();
}

/** The finding that covers a discrepancy, given the steps since the page was last loaded. */
export function covering(
  findings: Known[],
  discrepancy: Discrepancy,
  recent: Step[],
): Known | undefined {
  return findings.find((known) => {
    if (known.kind !== discrepancy.kind || !new RegExp(known.subject).test(discrepancy.subject))
      return false;
    const causes = recent.filter((step) => step.act !== "colleague" && isNamed(known, step));
    return explain(causes, discrepancy);
  });
}
