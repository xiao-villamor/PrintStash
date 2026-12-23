import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { Discrepancy, Kind } from "../observer/judge.ts";
import type { Act, Bare, Step, Trouble } from "./offers.ts";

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

const LISTS =
  /^(?:tree|folder tree|cards|folders|folder counts|deleted Models|deleted collections) at /;

const wordsOf = (step: Bare): string[] =>
  step.act === "favorite"
    ? [step.model, String(step.on)]
    : Object.entries(step)
        .filter(([key]) => key !== "act")
        .flatMap(([, value]) => value)
        .filter((value) => String(value) === value)
        .flatMap((value) => [value, value.slice(value.lastIndexOf("/") + 1)]);

const isNamed = ({ after }: Known, step: Step): boolean => {
  const own = "step" in step ? step.step : step;
  return after.some(
    ({ act, trouble }) => act === own.act && (!trouble || trouble === step.trouble),
  );
};

function explain(words: string[], { subject, expected, found }: Discrepancy): boolean {
  if (!words.some((word) => expected.includes(word) !== found.includes(word))) return false;
  if (!LISTS.test(subject)) return true;
  const own = new Set(words.flatMap((word) => word.split(", ")));
  const others = (list: string) =>
    list.split(", ").filter((entry) => entry !== "nothing" && !own.has(entry));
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
    return explain(
      causes.flatMap((step) => wordsOf("step" in step ? step.step : step)),
      discrepancy,
    );
  });
}
