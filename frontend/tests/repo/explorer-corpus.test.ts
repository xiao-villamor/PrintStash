/**
 * The corpus is what stays of a defect once it is fixed. A case must be readable by whoever
 * meets it later, hold nothing private, and fail loudly when it stops being true.
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { failureIn, outcomeOf } from "../e2e-real/explorer/confirm";
import {
  caseOf,
  CLASSES,
  corpus,
  judgeCase,
  keep,
  knownBesides,
  PRIORITIES,
  publishableFindings,
  publishableSteps,
  STATUSES,
  type Case,
  type Judgement,
  type Origin,
} from "../e2e-real/explorer/corpus";
import type { Finding } from "../e2e-real/explorer/journey";
import type { Known } from "../e2e-real/explorer/known";
import { artifact, WEIGHTS, type Step } from "../e2e-real/explorer/offers";
import type { Failure, Reduction } from "../e2e-real/explorer/reduce";
import { failuresOf } from "../e2e-real/explorer/same";
import type { Attempt } from "../e2e-real/explorer/scenes";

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
    });
  });

  it("keeps nothing private of the steps", () => {
    const step: Step = { act: "open-model", model: "someone@mail.example.org" };
    const failure: Failure = { sequence: [step, note], discrepancies: [lost] };
    const [same] = failuresOf([lost], [step, note]);
    const { sequence, minimal } = caseOf(origin, {
      failure: same,
      original: failure,
      minimal: failure,
    });
    expect([sequence, minimal]).toEqual(Array(2).fill([{ ...step, model: "[email]" }, note]));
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
    { text: "EACCES:/home", kept: "EACCES:[path]" },
    { text: "no /data/files/a.stl", kept: "no [path]" },
    { text: String.raw`open C:\Users\someone\a.stl`, kept: "open [path]" },
    { text: "sent to someone@mail.example.org", kept: "sent to [email]" },
    { text: "GET http://127.0.0.1:41234/x", kept: "GET http://[host]/x" },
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

describe("publishableSteps", () => {
  const upload = (name: string): Step => ({
    act: "upload",
    model: name,
    collection: null,
    files: [artifact(`${name}.gcode`)],
  });
  it("names a file anew, with the bytes of its new name", () => {
    const [step] = publishableSteps([upload("someone@mail.example.org")]);
    expect(step).toEqual({
      act: "upload",
      model: "[email]",
      collection: null,
      files: [artifact("[email]")],
    });
  });
  it("leaves the steps of an explorer as they are", () => {
    const steps = [note, upload("gear, small 3"), upload("lid (left) 4")];
    expect(publishableSteps(steps)).toEqual(steps);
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
  const both: Attempt = { end: "found", taken: [note], discrepancies: [lost, stale] };
  const skipped: Attempt = { end: "agrees", taken: [] };
  const silent: Attempt = { end: "inconclusive", taken: [], reason: "unreachable" };
  const judged = async (status: Case["status"], attempts: Attempt[]) => {
    let done = 0;
    const play = async () => attempts[done++];
    const judgement = await judgeCase({ ...caseFrom(lost), status }, play);
    return { ...judgement, done };
  };
  it("expects each of the failures that an open case was kept with", async () => {
    const one: Case = { ...caseFrom(lost), discrepancies: [lost, stale] };
    expect(await judgeCase(one, async () => both)).toMatchObject({ verdict: "as expected" });
  });
  it.each<{
    status: Case["status"];
    attempts: Attempt[];
    verdict: Judgement["verdict"];
    detail: string;
  }>([
    { status: "fixed", attempts: [agrees], verdict: "as expected", detail: "did not fail" },
    { status: "fixed", attempts: [fails], verdict: "wrong", detail: "it is back" },
    { status: "fixed", attempts: [other], verdict: "wrong", detail: "another reason" },
    { status: "fixed", attempts: [skipped], verdict: "no verdict", detail: "only 0" },
    { status: "open", attempts: [fails], verdict: "as expected", detail: "it still fails" },
    { status: "open", attempts: [silent, fails], verdict: "as expected", detail: "still fails" },
    { status: "open", attempts: [silent, silent], verdict: "no verdict", detail: "unreachable" },
    { status: "open", attempts: [other], verdict: "wrong", detail: "another reason" },
    { status: "open", attempts: [both], verdict: "wrong", detail: "also shows: page-disagrees" },
    { status: "open", attempts: [agrees, fails], verdict: "as expected", detail: "not in each" },
    { status: "open", attempts: [agrees, agrees, agrees], verdict: "wrong", detail: "as fixed" },
  ])("says $detail of a case that is $status", async ({ status, attempts, verdict, detail }) => {
    const judgement = await judged(status, attempts);
    expect(judgement).toMatchObject({ verdict, done: attempts.length });
    expect(judgement.detail).toContain(detail);
  });
});

describe("knownBesides", () => {
  const known: Known = {
    id: "stale",
    reason: "The page keeps the old description.",
    kind: "page-disagrees",
    subject: "^description at ",
    after: [{ act: "describe" }],
  };
  const besides = (sequence: Step[]) => knownBesides([known], { sequence, discrepancies: [stale] });
  it("leaves out the known finding that would hide the failure", () => {
    expect(besides([reload, note])).toEqual([]);
  });
  it.each<{ load: string; sequence: Step[] }>([
    { load: "the user loaded the page", sequence: [note, reload] },
    {
      load: "a colleague changed something",
      sequence: [note, { act: "colleague", step: { act: "delete", model: "clamp" } }],
    },
    {
      load: "a colleague overtook a change",
      sequence: [
        note,
        { act: "tag", model: "anvil", tags: [], tag: "petg", trouble: "overtaken" },
        { act: "back" },
      ],
    },
  ])("keeps a known finding whose step came before $load", ({ sequence }) => {
    expect(besides(sequence)).toEqual([known]);
  });
});

describe("failureIn", () => {
  const result = { ...origin, sequence: [note], discrepancies: [lost] };
  it("reads the journey of a result", () => {
    expect(failureIn(JSON.stringify({ ...result, verdict: "discrepancy" }))).toEqual(result);
  });
  it("leaves nothing private in what will be repeated", () => {
    const sequence: Step[] = [{ act: "open-model", model: "someone@mail.example.org" }];
    expect(failureIn(JSON.stringify({ ...result, sequence }))?.sequence).toEqual([
      { act: "open-model", model: "[email]" },
    ]);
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
  const counts = { attempts: 3, inconclusive: [], others: [] };
  it.each<{ reduction: Reduction; code: number; message: string }>([
    { reduction: reduced, code: 0, message: "was tried" },
    { reduction: { ...reduced, finished: false }, code: 0, message: "not everything" },
    { reduction: { ...reduced, shown: 2 }, code: 1, message: "unstable 2/3" },
    { reduction: { end: "unstable", shown: 1, ...counts }, code: 1, message: "unstable 1/3" },
    { reduction: { end: "no verdict", reason: "gone", ...counts }, code: 2, message: "gone" },
  ])("exits with $code and says $message", ({ reduction, code, message }) => {
    const outcome = outcomeOf(reduction, null);
    expect(outcome.code).toBe(code);
    expect(outcome.message).toContain(message);
  });

  it.each<{ status: Case["status"]; code: number }>([
    { status: "open", code: 0 },
    { status: "fixed", code: 1 },
  ])("exits with $code when the case was kept before as $status", ({ status, code }) => {
    const kept: Case = { ...caseFrom(lost), status };
    expect(outcomeOf(reduced, { kept, added: false }).code).toBe(code);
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
    for (const steps of [one.sequence, one.minimal]) expect(publishableSteps(steps)).toEqual(steps);
  });
});
