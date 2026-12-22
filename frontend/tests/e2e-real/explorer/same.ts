import { KINDS } from "../observer/judge.ts";
import type { Finding } from "./journey.ts";
import { intentOf, outcomeOf, type Step } from "./offers.ts";

const PLAIN = new Set(["type", "sort", "c", "cid"]);
const LISTS = new Set([
  "tree",
  "folder tree",
  "cards",
  "folders",
  "deleted Models",
  "deleted collections",
  "tags",
]);
const COUNTS = new Set(["total", "revisions"]);
const VALUES = new Set(["name", "description", "collection"]);
const BLANK = new Set(["", "none", "nothing"]);
const PART = /^(\S+) (.*?): (.*) → (.*)$/;

const blank = (text: string) =>
  text
    .replaceAll(/\b(?=[a-f]*\d)[\da-f]{12,}\b/g, "#")
    .replaceAll(/\d+/g, "#")
    .replaceAll(/\s+/g, " ")
    .trim();

/** The names and texts of some steps, the longest first. */
export function wordsOf(steps: Step[]): string[] {
  const words = new Set<string>();
  JSON.stringify(steps, (key, value) => {
    if (String(value) !== value || key === "act" || key === "trouble" || key === "sha256")
      return value;
    words.add(value);
    words.add(value.slice(value.lastIndexOf("/") + 1));
    return value;
  });
  return [...words].filter(Boolean).toSorted((a, b) => b.length - a.length || (a < b ? -1 : 1));
}

const withoutNames = (text: string, steps: Step[]) =>
  blank(wordsOf(steps).reduce((left, word) => left.replaceAll(word, "…"), text));

function pageAt(address: string): string {
  const { pathname, searchParams } = new URL(address, "http://page");
  if (pathname !== "/") return blank(pathname);
  const plain = [...searchParams.keys()].every((key) => PLAIN.has(key));
  return plain ? "the Library" : "the filtered Library";
}

type Topic = { fact: string; about: string };

function aboutOf({ kind, subject }: Finding): Topic {
  const [, fact, address] = /^(.*?) at (\/.*)$/.exec(subject) ?? [];
  if (fact) return { fact, about: `${fact} at ${pageAt(address)}` };
  const [, field] = /^(\w+) of /.exec(subject) ?? [];
  if (kind === "field-changed" && field) return { fact: field, about: `${field} of a Model` };
  const [, thing] = /^(Model|collection|file) (?!sent to)/.exec(subject) ?? [];
  if (thing) return { fact: "", about: `a ${thing}` };
  return { fact: "", about: blank(subject) };
}

function differenceOf(fact: string, { expected, found }: Finding, steps: Step[]): string | null {
  if (COUNTS.has(fact)) {
    const [owed, shown] = [Number(expected), Number(found)];
    if (Number.isNaN(owed) || Number.isNaN(shown)) return null;
    return shown > owed ? "too many" : "too few";
  }
  if (LISTS.has(fact)) {
    const entries = (text: string) => (BLANK.has(text) ? [] : text.split(", "));
    const amount = (list: string[], entry: string) => list.filter((one) => one === entry).length;
    const [owed, shown] = [entries(expected), entries(found)];
    const surplus = shown.filter((entry) => amount(shown, entry) > amount(owed, entry));
    const parts = [
      owed.some((entry) => amount(owed, entry) > amount(shown, entry)) && "lacks some",
      surplus.some((entry) => !owed.includes(entry)) && "shows others",
      surplus.some((entry) => owed.includes(entry)) && "repeats some",
    ];
    return parts.filter(Boolean).join(", ") || null;
  }
  if (!VALUES.has(fact)) return null;
  const value = found.replace(/^"(.*)"$/, "$1");
  const old = BLANK.has(value) || wordsOf(steps).includes(value);
  return old ? "an earlier value" : "a value that nobody gave";
}

function causeOf({ kind, subject }: Finding, fact: string, steps: Step[]): string {
  const last = steps.at(-1);
  if (!last) return "";
  const intent = intentOf(last);
  const asked =
    kind === "field-changed"
      ? intent.do === "edit" && Object.hasOwn(intent.set, fact)
      : wordsOf([last]).some((word) => subject.endsWith(` ${word}`));
  return asked ? "as asked in the last step" : "without being asked";
}

/** The Model or collection that a step is about, if it is about one. */
export function thingOf(step: Step): string[] {
  if (step.act === "repeat") return thingOf(step.step);
  if ("model" in step) return [step.model];
  return "collection" in step && step.collection !== null ? [step.collection] : [];
}

function originOf(thing: string, before: Step[]): string {
  let name = thing;
  for (const step of before.toReversed()) {
    if (step.trouble === "request-lost" || outcomeOf(step) === "refused") continue;
    const done = step.act === "repeat" ? step.step : step;
    if (done.act === "rename" && done.to === name) name = done.model;
    if (done.act === "rename-collection") {
      const parent = done.collection.split("/").slice(0, -1);
      const target = [...parent, done.to].join("/");
      if (name === target || name.startsWith(`${target}/`))
        name = done.collection + name.slice(target.length);
    }
    const made = done.act === "upload" || done.act === "create-collection";
    if (made && thingOf(done).includes(name)) return "one made in the journey";
  }
  return name;
}

function impossibleStep(steps: Step[]): string {
  const last = steps.at(-1);
  if (!last) return "no step";
  if (last.act === "upload" || (last.act === "create-collection" && !last.taken))
    return "a new one";
  const [thing] = thingOf(last);
  return thing === undefined ? "nothing in particular" : originOf(thing, steps.slice(0, -1));
}

const isKind = (text: string) => KINDS.find((kind) => kind === text);

function partsOf(text: string, steps: Step[]): string {
  const parts = text.split("; ").map((part) => {
    const [, kind, subject, expected, found] = PART.exec(part) ?? [];
    const known = isKind(kind ?? "");
    return known
      ? failureOf({ kind: known, subject, expected, found }, steps)
      : withoutNames(part, steps);
  });
  return [...new Set(parts)].toSorted().join("; ");
}

/**
 * What makes two discrepancies the same failure: the rule of the observer, the kind of thing it
 * is about and what the user would notice. Names, identities, amounts and times are left out.
 *
 * `steps` is the journey up to the discrepancy. It tells a change that was not kept from a value
 * that another action damaged, and an old value from one that nobody gave. A step that could not
 * be done is the same only for the same step: what it is about is followed back through its
 * renames to where it came from, so one that the journey no longer makes is another failure.
 */
export function failureOf(finding: Finding, steps: Step[]): string {
  const { kind, expected, found } = finding;
  const { fact, about } = aboutOf(finding);
  const say = (how: string) => [kind, about, how].join(" | ");
  switch (kind) {
    case "half-applied":
    case "refused-but-changed":
      return say(`[${partsOf(found, steps)}]`);
    case "field-changed":
      return say(
        `${differenceOf(fact, finding, steps) ?? `${withoutNames(expected, steps)} → ${withoutNames(found, steps)}`}, ${causeOf(finding, fact, steps)}`,
      );
    case "page-disagrees":
    case "reload-disagrees":
      return say(
        differenceOf(fact, finding, steps) ??
          `${withoutNames(expected, steps)} → ${withoutNames(found, steps)}`,
      );
    case "step-impossible": {
      const [reason, log = ""] = found.split("Call log:");
      const [, waited = ""] = /waiting for (.*?)(?: - |$)/.exec(log) ?? [];
      return say(`${impossibleStep(steps)}, ${withoutNames(`${reason} ${waited}`, steps)}`);
    }
    case "missing":
    case "returned":
    case "duplicated":
    case "unexpected":
    case "replaced":
    case "bytes-changed":
      return say(`${blank(expected)} → ${blank(found)}, ${causeOf(finding, fact, steps)}`);
    default:
      return say(`${withoutNames(expected, steps)} → ${withoutNames(found, steps)}`);
  }
}

/** The failures of a journey that ended in some discrepancies, in the order they were found. */
export const failuresOf = (findings: Finding[], steps: Step[]): string[] => [
  ...new Set(findings.map((finding) => failureOf(finding, steps))),
];
