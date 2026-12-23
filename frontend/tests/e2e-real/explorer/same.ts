import { KINDS, leaf } from "../observer/judge.ts";
import { overtakingOf } from "./colleague.ts";
import type { Finding } from "./journey.ts";
import { actOf, type Step } from "./domains.ts";
import { escaped } from "./names.ts";
import { doneBy, intentOf, outcomeOf, renamedBy } from "./offers.ts";

const PLAIN = new Set(["type", "sort", "c", "cid"]);
/** The facts of a page that are lists, which the observer writes as text. */
export const LISTS: ReadonlySet<string> = new Set([
  "tree",
  "folder tree",
  "cards",
  "folders",
  "deleted Models",
  "deleted collections",
  "tags",
  "collection tags",
  "documents",
  "attachments",
  "deleted multipart sets",
]);
const FOLDER_COUNTS = "folder counts";
const PARTS = "parts";
const QUANTITY = /(?<=^|, )\d+(?= )/g;
const COUNTS = new Set(["total", "revisions"]);
const BLANK = new Set(["", "none", "nothing"]);
const PART = /^(\S+) (.*?): (.*) → (.*)$/;
const THING = /^(Model|collection|file|document|multipart set) (?!sent to)(?:(.*?\.\w+) of )?(.*)$/;
const AMOUNT =
  /(?<!\d|\b(?:HTTP(?:\/[\d.]+)?|status(?: of)?|(?<!G-)code|exit(?:ed)?(?: with)?|signal|errno)["':=\s]*-?|\banswered |\berrors?(?: #?|\/)|\((?=[45]\d\d\)))\d+/gi;
const UNTOUCHED = "nothing that was changed";

/** Whether a step changed nothing, because it was refused or never reached the server. */
export const hadNoEffect = (step: Step) =>
  step.trouble === "request-lost" || outcomeOf(step) === "refused";

/** Whether a step asks the product to change something. */
export const isChange = (step: Step) => intentOf(step).do !== "look";

const blank = (text: string) =>
  text
    .replaceAll(/\S*\binstallation-\w+/g, "installation-…")
    .replaceAll(/\b(?=[a-f]*\d)[\da-f]{12,}\b/g, "#")
    .replaceAll(AMOUNT, "#")
    .replaceAll(/\s+/g, " ")
    .trim();

type Word = { word: string; slot: string };

function namesOf(steps: Step[]): Word[] {
  const names: Word[] = [];
  let list = "";
  JSON.stringify(steps, (key, value) => {
    const isEntry = /^\d+$/.test(key);
    if (!isEntry) list = key;
    if (String(value) !== value || key === "act" || key === "trouble" || key === "sha256")
      return value;
    const slot = isEntry ? list : key;
    names.push({ word: value, slot }, { word: leaf(value), slot });
    return value;
  });
  return names.filter(({ word }) => word);
}

/** The names and texts of some steps, the longest first. */
export const wordsOf = (steps: Step[]): string[] =>
  [...new Set(namesOf(steps).map(({ word }) => word))].toSorted(
    (a, b) => b.length - a.length || (a < b ? -1 : 1),
  );

function oldNames(steps: Step[]): Set<string> {
  const old = new Set<string>();
  for (const step of steps) {
    const renamed = hadNoEffect(step) ? null : renamedBy(step);
    if (renamed) old.add(renamed.from).add(leaf(renamed.from));
  }
  return old;
}

function roleOf(name: string, steps: Step[]): string {
  const own = namesOf(steps.slice(-1)).find(({ word }) => word === name);
  if (own) return `the ${own.slot} of the last step`;
  if (oldNames(steps).has(name)) return "an old name";
  return wordsOf(steps.filter(isChange)).includes(name) ? "something changed before" : UNTOUCHED;
}

function withRoles(text: string, steps: Step[]): string {
  const known = wordsOf(steps).filter((word) => roleOf(word, steps) !== UNTOUCHED);
  if (!known.length) return blank(text);
  const whole = String.raw`(?<![\p{L}\p{N}])(?:${known.map(escaped).join("|")})(?![\p{L}\p{N}])`;
  return blank(text.replaceAll(new RegExp(whole, "gu"), (word) => `<${roleOf(word, steps)}>`));
}

function pageAt(address: string): string {
  const { pathname, searchParams } = new URL(address, "http://page");
  if (pathname !== "/") return blank(pathname);
  const plain = [...searchParams.keys()].every((key) => PLAIN.has(key));
  return plain ? "the Library" : "the filtered Library";
}

/** The document, multipart set, Model or collection that a step is about, if it is about one. */
export function thingOf(step: Step): string[] {
  const done = doneBy(step);
  if ("document" in done) return [done.document];
  if ("set" in done) return [done.set];
  if ("models" in done) return [...done.models, ...("collections" in done ? done.collections : [])];
  if ("model" in done) return [done.model];
  return "collection" in done && done.collection !== null ? [done.collection] : [];
}

type Origin = { name: string; made: boolean };

function originOf(thing: string, before: Step[]): Origin {
  let name = thing;
  for (const step of before.toReversed()) {
    if (hadNoEffect(step)) continue;
    const done = doneBy(step);
    const renamed = renamedBy(step);
    if (renamed) {
      const { what, from, to } = renamed;
      if (name === to || (what === "collection" && name.startsWith(`${to}/`)))
        name = from + name.slice(to.length);
    }
    const act = actOf(done);
    const made = act.does === "change" && act.makes === true;
    if (made && thingOf(done).includes(name)) return { name, made };
  }
  return { name, made: false };
}

function modelBefore(steps: Step[]): Origin | null {
  const at = steps.findLastIndex((step) => "model" in doneBy(step));
  return at < 0 ? null : originOf(thingOf(steps[at])[0], steps.slice(0, at));
}

function historyOf(field: "description" | "collection", model: Origin, steps: Step[]): string[] {
  const values = field === "description" ? [""] : [];
  steps.forEach((step, at) => {
    const done = doneBy(step);
    const act = actOf(done);
    const written = act.does === "change" ? act.writes?.(done) : undefined;
    if (hadNoEffect(step) || written?.field !== field) return;
    if (originOf(written.model, steps.slice(0, at)).name !== model.name) return;
    values.push(...written.values);
  });
  return values;
}

function valueRole(text: string, history: string[], steps: Step[]): string {
  const value = BLANK.has(text) ? "" : text.replace(/^"(.*)"$/, "$1").replaceAll(" / ", "/");
  const own = history.toReversed().findIndex((one) => one === value);
  if (own === 0) return "its value";
  if (own === 1 || (own > 1 && value)) return "an earlier value of its own";
  return value ? roleOf(value, steps) : "nothing";
}

/** The entries of a list. A name with a comma is only read as one if it is among the `words`. */
export function entriesOf(text: string, words: string[]): string[] {
  const entries: string[] = [];
  for (let left = BLANK.has(text) ? "" : text; left;) {
    const known = words.find((word) => left === word || left.startsWith(`${word}, `));
    const entry = known ?? left.split(", ", 1)[0];
    entries.push(entry);
    left = left.slice(entry.length + 2);
  }
  return entries;
}

function listDifference({ expected, found }: Finding, steps: Step[]): string {
  const words = wordsOf(steps);
  const [owed, shown] = [entriesOf(expected, words), entriesOf(found, words)];
  const more = (list: string[], other: string[]) =>
    list.filter((entry) => {
      const amount = (all: string[]) => all.filter((one) => one === entry).length;
      return amount(list) > amount(other);
    });
  const say = (verb: string, entries: string[]) => {
    const roles = [...new Set(entries.map((entry) => roleOf(entry, steps)))].toSorted();
    return roles.length ? [`${verb} ${roles.join(" + ")}`] : [];
  };
  const surplus = more(shown, owed);
  return [
    ...say("lacks", more(owed, shown)),
    ...say(
      "shows",
      surplus.filter((entry) => !owed.includes(entry)),
    ),
    ...say(
      "repeats",
      surplus.filter((entry) => owed.includes(entry)),
    ),
  ].join(", ");
}

function countDifference({ expected, found }: Finding, steps: Step[]): string {
  const countsIn = (text: string) =>
    new Map(
      entriesOf(text, []).map((entry): [string, number] => {
        const at = entry.lastIndexOf(" ");
        return [entry.slice(0, at), Number(entry.slice(at + 1))];
      }),
    );
  const [owed, shown] = [countsIn(expected), countsIn(found)];
  const wrong = [...new Set([...owed.keys(), ...shown.keys()])].flatMap((name) => {
    const [right, now] = [owed.get(name), shown.get(name)];
    if (right === now) return [];
    const how =
      right === undefined
        ? "shows"
        : now === undefined
          ? "lacks"
          : now > right
            ? "too many in"
            : "too few in";
    return [`${how} ${roleOf(name, steps)}`];
  });
  return [...new Set(wrong)].toSorted().join(", ");
}

/** Whether a list of parts still has the one that was removed, and is right in all the rest. */
function keptPart({ expected, found }: Finding, part: string): "before others" | "last" | null {
  const held = found.split(", ");
  const owed = BLANK.has(expected) ? "" : expected;
  const isPart = new RegExp(String.raw`^\d+ ${escaped(part)} \((?:(?!\), ).)*\)$`);
  for (let from = 0; from < held.length; from += 1)
    for (let to = from + 1; to <= held.length; to += 1) {
      const rest = [...held.slice(0, from), ...held.slice(to)].join(", ");
      if (rest === owed && isPart.test(held.slice(from, to).join(", ")))
        return to < held.length ? "before others" : "last";
    }
  return null;
}

function partsDifference(finding: Finding, steps: Step[]): string {
  const done = steps.length ? doneBy(steps[steps.length - 1]) : null;
  const still = done?.act === "remove-part" ? keptPart(finding, done.part) : null;
  if (still) return `still has the part of the last step, ${still}`;
  const say = (text: string) => {
    const amounts = [...text.matchAll(QUANTITY)].map(([amount]) => amount);
    return `${withRoles(text, steps)} by ${amounts.join(", ") || "none"}`;
  };
  return `${say(finding.expected)} → ${say(finding.found)}`;
}

function copiesMore({ kind, expected, found }: Finding): string | null {
  const [before, now] = [expected, found].map((text) => /^(\d+) /.exec(text)?.[1]);
  if (kind !== "duplicated" || before === undefined || now === undefined) return null;
  return `${Number(now) - Number(before)} more`;
}

function aboutPaper(name: string, steps: Step[]): string {
  const at = name.lastIndexOf(" of ");
  const [paper, owner] = [name.slice(0, at), name.slice(at + 4)];
  if (at < 0 || roleOf(name, steps) !== UNTOUCHED || roleOf(paper, steps) === UNTOUCHED)
    return roleOf(name, steps);
  const role = roleOf(owner, steps);
  return role === "the model of the last step"
    ? roleOf(paper, steps)
    : `${roleOf(paper, steps)} of ${role}`;
}

type Topic = { fact: string; about: string; model: Origin | null };

function topicOf({ kind, subject }: Finding, steps: Step[]): Topic {
  const [, shown, address] = /^(.*?) at (\/.*)$/.exec(subject) ?? [];
  if (shown)
    return { fact: shown, about: `${shown} at ${pageAt(address)}`, model: modelBefore(steps) };
  const [, field, name] =
    /^(\w+) of (?!(?:file|collection) )(?:multipart set )?(.*)$/.exec(subject) ?? [];
  if (kind === "field-changed" && field)
    return {
      fact: field,
      about: `${field} of ${roleOf(name, steps)}`,
      model: originOf(name, steps),
    };
  const [, thing, file, owner] = THING.exec(subject) ?? [];
  if (!thing) {
    const about = kind === "field-changed" ? withRoles(subject, steps) : blank(subject);
    return { fact: "", about, model: null };
  }
  if (thing === "document")
    return { fact: "", about: `document: ${aboutPaper(owner, steps)}`, model: null };
  const roles = [file, owner].filter(Boolean).map((one) => roleOf(one, steps));
  return { fact: "", about: `${thing}: ${roles.join(" of ")}`, model: null };
}

function differenceOf({ fact, model }: Topic, finding: Finding, steps: Step[]): string {
  const { expected, found } = finding;
  if (LISTS.has(fact)) return listDifference(finding, steps);
  if (fact === PARTS) return partsDifference(finding, steps);
  const more = copiesMore(finding);
  if (more) return more;
  if (fact === FOLDER_COUNTS) return countDifference(finding, steps);
  if (COUNTS.has(fact) && Number(expected) !== Number(found) && Number(found) >= 0)
    return Number(found) > Number(expected) ? "too many" : "too few";
  if (fact !== "description" && fact !== "collection")
    return `${withRoles(expected, steps)} → ${withRoles(found, steps)}`;
  const history = model ? historyOf(fact, model, steps) : [];
  return `${valueRole(expected, history, steps)} → ${valueRole(found, history, steps)}`;
}

function impossibility({ found }: Finding, steps: Step[]): string {
  const [reason, log] = found.split("Call log:");
  const [, waited = ""] = /waiting for (.*?)(?: - |$)/.exec(log ?? "") ?? [];
  const there = log?.includes("locator resolved to") ? "it is there" : "it is not there";
  const [thing] = steps.slice(-1).flatMap(thingOf);
  const { name, made } = originOf(thing ?? "nothing in particular", steps);
  const origin = made ? "one made in the journey" : name;
  return `${origin}, ${withRoles(`${reason} ${waited}`, steps)}${log ? `, ${there}` : ""}`;
}

const isKind = (text: string) => KINDS.find((kind) => kind === text);

function withOvertaking(step: Step): Step[] {
  const change = overtakingOf(step, { models: [] });
  return change ? [{ act: "colleague", step: change }, step] : [step];
}

function partsOf(text: string, steps: Step[]): string {
  const parts = text.split("; ").map((part) => {
    const [, kind, subject, expected, found] = PART.exec(part) ?? [];
    const known = isKind(kind ?? "");
    return known
      ? failureOf({ kind: known, subject, expected, found }, steps)
      : withRoles(part, steps);
  });
  return [...new Set(parts)].toSorted().join("; ");
}

/**
 * What makes two discrepancies the same failure: the rule of the observer, what it is about and
 * what the user would notice. Identities, amounts and times are left out, and a number that says
 * which error it was is not. How many of a part a set needs and how many copies there are too many
 * are what is wrong, so these amounts stay.
 *
 * `journey` is what was done up to the discrepancy, by the user and by their colleague. A name or
 * text is replaced by its part in the journey: named by the last step, an old name, changed
 * before, or none of these. So another Model may stand in for the first, but not one with another
 * part. A step that could not be done must also be about a thing that came from the same place,
 * and find it or miss it alike.
 */
export function failureOf(finding: Finding, journey: Step[]): string {
  const steps = journey.flatMap(withOvertaking);
  const { kind, found } = finding;
  const topic = topicOf(finding, steps);
  const say = (how: string) => [kind, topic.about, how].join(" | ");
  if (kind === "half-applied" || kind === "refused-but-changed") return say(partsOf(found, steps));
  if (kind === "step-impossible") return say(impossibility(finding, steps));
  return say(differenceOf(topic, finding, steps));
}

/** The failures of a journey that ended in some discrepancies, in the order they were found. */
export const failuresOf = (findings: Finding[], steps: Step[]): string[] => [
  ...new Set(findings.map((finding) => failureOf(finding, steps))),
];
