/**
 * The corpus is what stays of a defect once it is fixed. A case must be readable by whoever
 * meets it later, hold nothing private, and fail loudly when it stops being true.
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { failureIn, outcomeOf } from "../e2e-real/explorer/commands";
import {
  caseOf,
  CLASSES,
  corpus,
  judgeCase,
  keep,
  knownBesides,
  PRIORITIES,
  publishableFindings,
  STATUSES,
  type Case,
  type Judgement,
  type Origin,
} from "../e2e-real/explorer/corpus";
import type { Finding } from "../e2e-real/explorer/journey";
import { knownFindings } from "../e2e-real/explorer/known";
import { WEIGHTS, type Step } from "../e2e-real/explorer/offers";
import type { Attempt, Failure, Reduction } from "../e2e-real/explorer/reduce";
import { failuresOf } from "../e2e-real/explorer/same";

const origin: Origin = {
  commit: "0".repeat(40),
  changed: false,
  seed: 7,
  generator: { name: "seeded", version: "1" },
  startState: "stocked",
};
const note: Step = { act: "describe", model: "anvil", text: "Print 9 of these" };
const reload: Step = { act: "reload" };
const lost: Finding = {
  kind: "field-changed",
  subject: "description of anvil",
  expected: '"Print 9 of these"',
  found: '""',
};
const stale: Finding = {
  kind: "page-disagrees",
  subject: "description at /models/1",
  expected: "Print 9 of these",
  found: "nothing",
};
const caseFrom = (finding: Finding, changes: Partial<Origin> = {}) => {
  const minimal: Failure = { sequence: [note], discrepancies: [finding] };
  const original: Failure = { sequence: [reload, note], discrepancies: [finding] };
  const [failure] = failuresOf([finding], [note]);
  return caseOf({ ...origin, ...changes }, { failure, original, minimal });
};

describe("caseOf", () => {
  it("keeps what is needed to understand a failure", () => {
    expect(caseFrom(lost)).toMatchObject({
      ...origin,
      status: "open",
      class: "product",
      priority: "high",
      sequence: [reload, note],
      minimal: [note],
      expected: ['description of anvil: "Print 9 of these"'],
      observed: ['field-changed: ""'],
    });
  });

  it("names the same failure alike wherever it was found", () => {
    const { id } = caseFrom(lost);
    expect(caseFrom(lost, { seed: 99, commit: "1".repeat(40) }).id).toBe(id);
    expect(caseFrom(stale).id).not.toBe(id);
  });

  it.each([
    { found: "net::ERR_CONNECTION_REFUSED", expected: "infrastructure" },
    { found: "status 500", expected: "product" },
  ])("is of class $expected when a request ends in $found", ({ found, expected }) => {
    const finding: Finding = {
      kind: "request-unhandled",
      subject: "GET /api/v1/models",
      expected: "a notice",
      found,
    };
    expect(caseFrom(finding).class).toBe(expected);
  });

  it("refuses a minimal journey that does not show the failure", () => {
    const failure: Failure = { sequence: [note], discrepancies: [stale] };
    expect(() =>
      caseOf(origin, { failure: "another", original: failure, minimal: failure }),
    ).toThrow("does not show");
  });
});

describe("publishableFindings", () => {
  const finding = (found: string): Finding => ({
    kind: "console-error",
    subject: "browser",
    expected: "no error",
    found,
  });
  it.each([
    { text: "Error at /home/someone/checkout/app.ts:3", kept: "Error at [path]" },
    { text: "open file:///Users/someone/a.ts failed", kept: "open [path] failed" },
    { text: "password=hunter2 was refused", kept: "password=[hidden] was refused" },
    { text: "PATCH /api/v1/models/3 failed", kept: "PATCH /api/v1/models/3 failed" },
  ])("turns $text into $kept", ({ text, kept }) => {
    expect(publishableFindings([finding(text)])[0].found).toBe(kept);
  });

  it("does not change which failure it is", () => {
    const findings: Finding[] = [
      { ...stale, subject: "tree at /?c=tools", expected: "a, b", found: "a" },
      { ...stale, subject: "deleted Models at /settings?section=trash", found: "a" },
    ];
    expect(failuresOf(publishableFindings(findings), [])).toEqual(failuresOf(findings, []));
  });
});

describe("keep", () => {
  let directory = "";
  beforeEach(() => {
    directory = mkdtempSync(join(tmpdir(), "corpus-"));
  });
  afterEach(() => rmSync(directory, { recursive: true }));

  it("stores a case that the corpus then lists", () => {
    const one = caseFrom(lost);
    expect(keep(one, directory)).toEqual({ kept: one, added: true });
    expect(corpus(directory)).toEqual([one]);
  });

  it("does not open again a case that is marked as fixed", () => {
    const fixed: Case = { ...caseFrom(lost), status: "fixed" };
    keep(fixed, directory);
    expect(keep(caseFrom(lost), directory)).toEqual({ kept: fixed, added: false });
    expect(corpus(directory)).toEqual([fixed]);
  });
});

describe("judgeCase", () => {
  const agrees: Attempt = { end: "agrees", taken: [note] };
  const fails: Attempt = { end: "found", taken: [note], discrepancies: [lost] };
  const other: Attempt = { end: "found", taken: [note], discrepancies: [stale] };
  const skipped: Attempt = { end: "agrees", taken: [] };
  const silent: Attempt = { end: "inconclusive", reason: "unreachable" };
  it.each<{
    name: string;
    status: Case["status"];
    attempt: Attempt;
    verdict: Judgement["verdict"];
  }>([
    { name: "a fixed case that agrees", status: "fixed", attempt: agrees, verdict: "as expected" },
    { name: "a fixed case that is back", status: "fixed", attempt: fails, verdict: "wrong" },
    { name: "a fixed case with a new failure", status: "fixed", attempt: other, verdict: "wrong" },
    { name: "an open case that fails", status: "open", attempt: fails, verdict: "as expected" },
    { name: "an open case that agrees", status: "open", attempt: agrees, verdict: "wrong" },
    { name: "an open case with a new failure", status: "open", attempt: other, verdict: "wrong" },
    {
      name: "steps that are impossible now",
      status: "fixed",
      attempt: skipped,
      verdict: "no verdict",
    },
    {
      name: "an attempt without a verdict",
      status: "open",
      attempt: silent,
      verdict: "no verdict",
    },
  ])("calls $name $verdict", ({ status, attempt, verdict }) => {
    expect(judgeCase({ ...caseFrom(lost), status }, attempt).verdict).toBe(verdict);
  });
});

describe("knownBesides", () => {
  const lostAnswer: Step = { ...note, trouble: "answer-lost" };
  const ids = (sequence: Step[]) =>
    knownBesides(knownFindings(), { sequence, discrepancies: [stale] }).map(({ id }) => id);
  it("leaves out the known finding that would hide the failure", () => {
    expect(ids([reload, lostAnswer])).not.toContain("stale-after-lost-answer");
  });
  it("keeps a known finding whose step came before the page was loaded", () => {
    expect(ids([lostAnswer, reload])).toContain("stale-after-lost-answer");
  });
});

describe("failureIn", () => {
  const result = { ...origin, sequence: [note], discrepancies: [lost] };
  it("reads the journey of a result", () => {
    expect(failureIn(JSON.stringify({ ...result, verdict: "discrepancy" }))).toEqual(result);
  });
  it.each([
    { name: "nothing found", text: JSON.stringify({ ...result, discrepancies: [] }) },
    { name: "no steps", text: JSON.stringify({ ...result, sequence: [] }) },
    { name: "no result at all", text: "null" },
  ])("has nothing to reduce in $name", ({ text }) => {
    expect(failureIn(text)).toBeNull();
  });
});

describe("outcomeOf", () => {
  const reduced: Reduction = {
    end: "reduced",
    failure: "x",
    minimal: { sequence: [note], discrepancies: [lost] },
    shown: 3,
    finished: true,
    others: [],
    attempts: 12,
    inconclusive: [],
  };
  const counts = { attempts: 3, inconclusive: [] };
  it.each<{ reduction: Reduction; code: number; message: string }>([
    { reduction: reduced, code: 0, message: "nothing more can go" },
    { reduction: { ...reduced, finished: false }, code: 0, message: "the time ran out" },
    { reduction: { ...reduced, shown: 2 }, code: 1, message: "unstable 2/3" },
    { reduction: { end: "unstable", shown: 1, ...counts }, code: 1, message: "unstable 1/3" },
    { reduction: { end: "no verdict", reason: "gone", ...counts }, code: 2, message: "gone" },
  ])("exits with $code and says $message", ({ reduction, code, message }) => {
    const outcome = outcomeOf(reduction);
    expect(outcome.code).toBe(code);
    expect(outcome.message).toContain(message);
  });
});

describe("corpus", () => {
  const kept = corpus();
  it("is not empty", () => {
    expect(kept.length).toBeGreaterThan(0);
  });
  it.each(kept)("holds a whole case in $id", (one) => {
    expect(STATUSES).toContain(one.status);
    expect(CLASSES).toContain(one.class);
    expect(PRIORITIES).toContain(one.priority);
    expect(one.commit).toMatch(/^[\da-f]{40}$/);
    expect(one.minimal.length).toBeLessThanOrEqual(one.sequence.length);
    for (const { act } of [...one.minimal, ...one.sequence])
      expect(Object.keys(WEIGHTS)).toContain(act);
    expect(failuresOf(one.discrepancies, one.minimal)).toContain(one.failure);
  });
  it.each(kept)("holds nothing private in $id", (one) => {
    expect(publishableFindings(one.discrepancies)).toEqual(one.discrepancies);
    expect(JSON.stringify(one)).not.toMatch(/\/(?:home|root|Users|tmp)\/|@|127\.0\.0\.1/);
  });
});
