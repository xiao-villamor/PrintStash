import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { sha256 } from "../observer/api.ts";
import { redact } from "../observer/redact.ts";
import type { StartState } from "./act.ts";
import { recentOf, type Finding, type Recognise } from "./journey.ts";
import { covering, type Known } from "./known.ts";
import type { Step } from "./domains.ts";
import { artifact } from "./files.ts";
import { doneBy, trialOf } from "./offers.ts";
import { countedFor, TIMES, type Failure } from "./reduce.ts";
import { failureOf, failuresOf, hadNoEffect, isChange } from "./same.ts";
import type { Attempt } from "./scenes.ts";

const CORPUS = join(import.meta.dirname, "corpus");

export const STATUSES = ["open", "fixed"] as const;
export const CLASSES = ["product", "infrastructure"] as const;
export const PRIORITIES = ["high", "medium", "low"] as const;

/** Where a journey was found, which is enough to find it again. */
export type Origin = {
  commit: string;
  changed: boolean;
  seed: number;
  generator: { name: string; version: string };
  startState: StartState;
};

/**
 * A failure that was confirmed in new installations, with the shortest journey that shows it.
 *
 * `sequence` is the journey that found it and `minimal` is the one to repeat. An open case must
 * go on failing in the same way, and a fixed one must not fail at all. `changed` says that the
 * checkout differed from `commit`.
 */
export type Case = Origin & {
  id: string;
  status: (typeof STATUSES)[number];
  class: (typeof CLASSES)[number];
  priority: (typeof PRIORITIES)[number];
  note: string;
  failure: string;
  sequence: Step[];
  minimal: Step[];
  discrepancies: Finding[];
};

const PRIORITY = {
  missing: "high",
  returned: "high",
  duplicated: "high",
  unexpected: "high",
  replaced: "high",
  "bytes-changed": "high",
  "field-changed": "high",
  "half-applied": "high",
  "refused-but-changed": "high",
  "work-failed": "high",
  "command-missing": "high",
  "command-extra": "high",
  "command-wrong-file": "high",
  exposed: "high",
  withheld: "medium",
  "api-error": "medium",
  "refused-in-silence": "medium",
  "page-disagrees": "medium",
  "page-incomplete": "medium",
  "reload-disagrees": "medium",
  "step-impossible": "medium",
  "page-never-settles": "medium",
  "needless-error": "medium",
  "page-error": "low",
  "console-error": "low",
  "request-unhandled": "low",
} satisfies Record<Finding["kind"], Case["priority"]>;
const TRANSPORT = /\bnet::ERR_|\bE(?:CONN\w+|PIPE|NOSPC|MFILE)\b|\bdid not answer\b/;
const PRIVATE: [RegExp, string][] = [
  [
    /(?:file:\/\/)?(?<![\w.-])\/(?:home|root|Users|tmp|var|opt|mnt|srv|private|data|etc|usr|media|workspace|app|run)(?![\w-])[^\s"',;)]*/g,
    "[path]",
  ],
  [/(?<![\w/.~-])~[\w.-]*\/[^\s"',;)]*/g, "[path]"],
  [/\b[A-Za-z]:[\\/]+[^\s"',;)]*/g, "[path]"],
  [/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g, "[email]"],
  [/\b(?:localhost|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?\b|\[[\da-f]*:[\da-f:]*\](?::\d+)?/g, "[host]"],
  [
    /(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.(?:local|lan|home|internal|intranet|localdomain)(?![\w-]|\.\w)(?::\d+)?/gi,
    "[host]",
  ],
  [/(?<=:\/\/(?:\[hidden\]@)?)[\w-]+(?![\w.-])(?::\d+)?/g, "[host]"],
];

const publishable = (text: string) =>
  PRIVATE.reduce((left, [what, name]) => left.replaceAll(what, name), redact(text));

/** The same steps without anything private. A file is another one once its name changes. */
export const publishableSteps = (steps: Step[]): Step[] =>
  JSON.parse(JSON.stringify(steps), (_key, value) => {
    if (String(value) === value) return publishable(value);
    return value?.sha256 === undefined ? value : artifact(value.name);
  });

/** What was found, without credentials or paths of the machine it was found on. */
export const publishableFindings = (findings: Finding[]): Finding[] =>
  findings.map(({ kind, subject, expected, found }) => ({
    kind,
    subject: publishable(subject),
    expected: publishable(expected),
    found: publishable(found),
  }));

/**
 * The open case of a reduced failure. Its name depends only on the failure and the acts that
 * show it, so the same defect found twice is one case.
 */
export function caseOf(
  origin: Origin,
  { failure, original, minimal }: { failure: string; original: Failure; minimal: Failure },
): Case {
  const shown = minimal.discrepancies.find((one) =>
    failuresOf([one], minimal.sequence).includes(failure),
  );
  if (!shown) throw new Error(`The minimal journey does not show ${failure}`);
  const { commit, changed, seed, generator, startState } = origin;
  return {
    id: `${shown.kind}-${sha256(Buffer.from(JSON.stringify([failure, minimal.sequence.map(trialOf)]))).slice(0, 10)}`,
    status: "open",
    class: TRANSPORT.test(shown.found) ? "infrastructure" : "product",
    priority: PRIORITY[shown.kind],
    note: "",
    failure: publishable(failure),
    commit,
    changed,
    seed,
    generator: { name: generator.name, version: generator.version },
    startState,
    sequence: publishableSteps(original.sequence),
    minimal: publishableSteps(minimal.sequence),
    discrepancies: publishableFindings(minimal.discrepancies),
  };
}

/** The case that is in the corpus, and whether it was not there before. */
export type Kept = { kept: Case; added: boolean };

/** Keep a case, unless it is there already. */
export function keep(one: Case, directory = CORPUS): Kept {
  mkdirSync(directory, { recursive: true });
  const file = join(directory, `${one.id}.json`);
  if (existsSync(file)) return { kept: JSON.parse(readFileSync(file, "utf8")), added: false };
  writeFileSync(file, `${JSON.stringify(one, null, 2)}\n`);
  return { kept: one, added: true };
}

/** Every case that is kept, in the order of their names. */
export function corpus(directory = CORPUS): Case[] {
  if (!existsSync(directory)) return [];
  return readdirSync(directory)
    .filter((name) => name.endsWith(".json"))
    .toSorted()
    .map((name) => JSON.parse(readFileSync(join(directory, name), "utf8")));
}

/**
 * The known findings without those that cover a failure, which would hide it. A failure that a
 * known finding covers can only be reported by a journey that did not have that finding.
 */
export function knownBesides(
  known: Known[],
  { sequence, discrepancies }: Pick<Failure, "sequence" | "discrepancies">,
): Known[] {
  const recent = recentOf(sequence);
  return known.filter(
    (one) =>
      !discrepancies.some(
        ({ kind, ...rest }) =>
          kind !== "step-impossible" &&
          kind !== "page-never-settles" &&
          covering([one], { kind, ...rest }, recent),
      ),
  );
}

/**
 * Recognise the open cases of a corpus among what was found, by the rule of `same.ts`.
 *
 * Only the failure that a case was kept for tells it. The others that it was kept with are its
 * consequences, and are recognised beside that failure and never alone. The changes before the
 * last step of a case were needed to show it, and so was what went wrong around any of its steps.
 * Without them, in the same order, the failure is another one. Who made a multipart set plays no
 * part in it.
 */
export function recogniserOf(cases: Case[]): Recognise {
  const actionOf = (step: Step) => {
    const done = doneBy(step);
    return trialOf(done.act === "new-set" ? done : { ...step, trouble: undefined });
  };
  const causesOf = (steps: Step[]) =>
    steps.filter((step, at) => step.trouble || (isChange(step) && at < steps.length - 1));
  const isLike = (cause: Step, step: Step) =>
    actionOf(cause) === actionOf(step) &&
    (cause.trouble ? step.trouble === cause.trouble : !hadNoEffect(step));
  const happened = (causes: Step[], steps: Step[]) => {
    let left = causes;
    for (const step of steps) if (left.length && isLike(left[0], step)) left = left.slice(1);
    return !left.length;
  };
  const open = cases
    .filter(({ status }) => status === "open")
    .map(({ id, failure, discrepancies, minimal }) => ({
      id,
      failure,
      causes: causesOf(minimal),
      failures: new Set(failuresOf(discrepancies, minimal).map(publishable)).add(failure),
    }));
  return (findings, steps) => {
    const failures = publishableFindings(findings).map((one) => publishable(failureOf(one, steps)));
    const met = open.filter(
      ({ failure, causes }) => failures.includes(failure) && happened(causes, steps),
    );
    return failures.map(
      (failure) =>
        (met.find((one) => one.failure === failure) ?? met.find((one) => one.failures.has(failure)))
          ?.id,
    );
  };
}

/** `repeated` says why an attempt had no verdict and was made again. */
export type Judgement = {
  verdict: "as expected" | "wrong" | "no verdict";
  detail: string;
  repeated: string[];
};

/**
 * Whether a case still behaves as its status says. An open case is only said to be gone if it
 * did not fail in as many attempts as were needed to confirm it. A failure before the first
 * step says nothing about a case that has steps, so that attempt is made again.
 */
export async function judgeCase(
  { status, failure, minimal, discrepancies }: Case,
  play: () => Promise<Attempt>,
): Promise<Judgement> {
  const repeated: string[] = [];
  const say = (verdict: Judgement["verdict"], detail: string) => ({ verdict, detail, repeated });
  const isOpen = status === "open";
  const kept = isOpen ? failuresOf(discrepancies, minimal) : [failure];
  for (let time = 1; time <= (isOpen ? TIMES : 1); time += 1) {
    let attempt = countedFor(minimal, await play());
    if (attempt.end === "inconclusive") {
      repeated.push(attempt.reason);
      attempt = countedFor(minimal, await play());
    }
    if (attempt.end === "inconclusive") return say("no verdict", attempt.reason);
    if (attempt.end === "agrees") {
      const { length } = attempt.taken;
      if (length === minimal.length) continue;
      return say("no verdict", `only ${length} of its steps are possible`);
    }
    const failures = failuresOf(attempt.discrepancies, attempt.taken);
    if (!failures.includes(failure))
      return say("wrong", `it fails for another reason: ${failures.join("; ")}`);
    const others = failures.filter((one) => !kept.includes(one));
    const again = `${isOpen ? "it still fails" : "it is back"}${time > 1 ? `, but not in each of ${time} attempts` : ""}`;
    if (others.length) return say("wrong", `${again}, and also shows: ${others.join("; ")}`);
    return say(isOpen ? "as expected" : "wrong", again);
  }
  return isOpen
    ? say("wrong", `it did not fail in ${TIMES} attempts, so mark it as fixed`)
    : say("as expected", "it did not fail");
}
