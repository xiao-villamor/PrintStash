import { readFileSync } from "node:fs";
import { join } from "node:path";
import { minus, type Discrepancy, type Kind } from "../observer/judge.ts";
import type { Trouble } from "./act.ts";
import type { Step } from "./domains.ts";
import { doneBy } from "./offers.ts";
import { entriesOf, hadNoEffect, LISTS, thingOf, wordsOf } from "./same.ts";

/**
 * A defect of the product that is written down already, so that a journey goes on after it.
 *
 * It covers a discrepancy only if everything matches: the kind, the subject, and a step since
 * the page was last loaded that is named in `after` and whose own words are what differs. In a
 * list, such as the sidebar's tree, nothing else may differ, and what never took effect may be
 * shown there and not be missing. What a page says of one Model counts only while its user has
 * not gone to another page. `found` is a pattern for the whole text that was observed, for a
 * discrepancy that is not about a list.
 *
 * `after` is null for what changes without its user, such as what a printer does. Then `found`
 * alone tells it, so it is for one fact of one page only. It is "start" for what goes wrong only
 * while a start is prepared: once the user did something, the same is another failure.
 */
export type Known = {
  id: string;
  reason: string;
  kind: Kind;
  subject: string;
  found?: string;
} & (
  | { after: { act: Step["act"]; trouble?: Trouble }[] }
  | { after: null | "start"; found: string }
);

/** The findings written down beside this file. */
export const knownFindings = (): Known[] =>
  JSON.parse(readFileSync(join(import.meta.dirname, "known-findings.json"), "utf8"));

const isNamed = ({ after }: Known, step: Step): boolean =>
  Array.isArray(after) &&
  after.some(
    ({ act, trouble }) => act === doneBy(step).act && (!trouble || trouble === step.trouble),
  );

const ABOUT_MODEL = /^(?:name|description|collection|tags|favorite|revisions) at \/models\//;

function isStillThere(cause: Step, recent: Step[]): boolean {
  return recent.slice(recent.lastIndexOf(cause) + 1).every((step) => {
    const done = doneBy(step);
    return step.act === "colleague" || ("model" in done && done.act !== "open-model");
  });
}

function ownWords(step: Step): string[] {
  const done = doneBy(step);
  return done.act === "tag" ? done.tag.split(/\s+/) : wordsOf([step]);
}

function explainList(causes: Step[], { expected, found }: Discrepancy): boolean {
  const words = [...causes.flatMap(ownWords), ...wordsOf(causes)];
  const same = (a: string, b: string) => a === b;
  const [owed, shown] = [entriesOf(expected, words), entriesOf(found, words)];
  const [lacking, surplus] = [minus(owed, shown, same), minus(shown, owed, same)];
  const applied = causes.filter((step) => !hadNoEffect(step));
  return (
    lacking.length + surplus.length > 0 &&
    !minus(lacking, applied.flatMap(ownWords), same).length &&
    !minus(surplus, causes.flatMap(ownWords), same).length
  );
}

function explainText(causes: Step[], { expected, found }: Discrepancy): boolean {
  const deleted = /, as (.*) is deleted$/.exec(expected)?.[1];
  if (deleted !== undefined)
    return causes.flatMap(thingOf).some((thing) => `${deleted}/`.startsWith(`${thing}/`));
  const values = causes
    .map(doneBy)
    .flatMap((step) => (step.act === "favorite" ? [String(step.on)] : []));
  const words = [...wordsOf(causes), ...values];
  return words.some((word) => expected.includes(word) !== found.includes(word));
}

function explain(known: Known, recent: Step[], discrepancy: Discrepancy): boolean {
  const { subject, found } = discrepancy;
  const causes = recent
    .filter((step) => step.act !== "colleague" && isNamed(known, step))
    .filter((step) => !ABOUT_MODEL.test(subject) || isStillThere(step, recent));
  if (known.found !== undefined && !new RegExp(`^(?:${known.found})$`).test(found)) return false;
  if (!Array.isArray(known.after)) return true;
  const isList = LISTS.has(subject.split(" at /")[0]);
  return (isList ? explainList : explainText)(causes, discrepancy);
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
      explain(known, recent, discrepancy),
  );
}
