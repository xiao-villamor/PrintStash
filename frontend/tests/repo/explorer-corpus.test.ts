/**
 * The corpus is what stays of a defect once it is fixed. A case must be readable by whoever
 * meets it later, hold nothing private, and fail loudly when it stops being true.
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Trouble } from "../e2e-real/explorer/act";
import type { Step } from "../e2e-real/explorer/domains";
import { artifact } from "../e2e-real/explorer/files";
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
  recogniserOf,
  STATUSES,
  type Case,
  type Judgement,
  type Origin,
} from "../e2e-real/explorer/corpus";
import type { Finding } from "../e2e-real/explorer/journey";
import type { Known } from "../e2e-real/explorer/known";
import { WEIGHTS } from "../e2e-real/explorer/offers";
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
    { text: "open('/workspace/app/db.sqlite')", kept: "open('[path]')" },
    { text: "no /app/data/a.gcode", kept: "no [path]" },
    { text: "no /run/user/1000/x", kept: "no [path]" },
    { text: "read ~/work/a.txt", kept: "read [path]" },
    { text: "read ~someone/a.txt", kept: "read [path]" },
    { text: "GET http://nas.local:9000/bucket", kept: "GET http://[host]/bucket" },
    { text: "printer.lan:7125 refused", kept: "[host] refused" },
    { text: "GET http://nas:9000/bucket", kept: "GET http://[host]/bucket" },
    ...[
      "PATCH /api/v1/models/3 failed",
      "no /models/approved/a",
      "about ~ 3 / 4",
      "Error at app.ts:3",
      "visit https://react.dev/errors/418",
      "a.localised name",
    ].map((text) => ({ text, kept: text })),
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
  const fails: Attempt = {
    end: "found",
    taken: [note],
    discrepancies: [lost],
    besides: [],
    said: [],
  };
  const other: Attempt = {
    end: "found",
    taken: [note],
    discrepancies: [stale],
    besides: [],
    said: [],
  };
  const both: Attempt = {
    end: "found",
    taken: [note],
    discrepancies: [lost, stale],
    besides: [],
    said: [],
  };
  const early: Attempt = { ...other, taken: [] };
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
    { status: "fixed", attempts: [early, agrees], verdict: "as expected", detail: "did not fail" },
    { status: "fixed", attempts: [early, fails], verdict: "wrong", detail: "it is back" },
    { status: "fixed", attempts: [early, early], verdict: "no verdict", detail: "page-disagrees" },
    { status: "open", attempts: [early, fails], verdict: "as expected", detail: "still fails" },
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

describe("judgeCase with an attempt that had no verdict", () => {
  it("keeps why it was made again", async () => {
    const attempts: Attempt[] = [
      { end: "inconclusive", taken: [], reason: "unreachable" },
      { end: "agrees", taken: [note] },
    ];
    const fixed: Case = { ...caseFrom(lost), status: "fixed" };
    const { verdict, repeated } = await judgeCase(fixed, async () => attempts.splice(0, 1)[0]);
    expect({ verdict, repeated }).toEqual({ verdict: "as expected", repeated: ["unreachable"] });
  });
});

describe("recogniserOf", () => {
  const open: Case = { ...caseFrom(lost), id: "the-note", discrepancies: [lost, stale] };
  const recognised = (findings: Finding[], steps: Step[] = [note], cases = [open]) =>
    recogniserOf(cases)(findings, steps);
  it("recognises the failure of a case after other steps", () => {
    expect(recognised([lost], [reload, note])).toEqual(["the-note"]);
  });
  it("recognises it of another Model", () => {
    const step: Step = { act: "describe", model: "lid 3", text: "Else" };
    const found = { ...lost, subject: "description of lid 3", expected: '"Else"' };
    expect(recognised([found], [step])).toEqual(["the-note"]);
  });
  it("recognises what the case was kept with beside its failure", () => {
    expect(recognised([stale, lost])).toEqual(["the-note", "the-note"]);
  });
  it.each<{ what: string; found: Finding[]; steps?: Step[]; cases?: Case[] }>([
    { what: "a consequence alone", found: [stale] },
    { what: "another value", found: [{ ...lost, found: '"Print"' }] },
    { what: "a Model that was not changed", found: [{ ...lost, subject: "description of clamp" }] },
    { what: "the failure after another step", found: [lost], steps: [note, reload] },
    { what: "a case that is fixed", found: [lost], cases: [{ ...open, status: "fixed" }] },
  ])("does not recognise $what", ({ found, steps, cases }) => {
    expect(recognised(found, steps, cases)).toEqual([undefined]);
  });
  it("recognises each open case that is kept", () => {
    for (const one of corpus().filter(({ status }) => status === "open"))
      expect(recogniserOf([one])(one.discrepancies, one.minimal)).toEqual(
        one.discrepancies.map(() => one.id),
      );
  });
  describe("of a part that cannot be removed", () => {
    const [fixed] = corpus().filter(({ id }) => id === "field-changed-ae964a9c61");
    const kept: Case = { ...fixed, status: "open" };
    const make: Step = {
      act: "new-set",
      set: "kit",
      collection: null,
      description: "Glue it",
      models: ["anvil", "clamp", "hinge"],
    };
    const removing = (part: string): Step[] => [
      make,
      { act: "open-set", set: "kit", collection: null },
      { act: "remove-part", set: "kit", part },
    ];
    const recognisedAs = (expected: string, found: string, steps: Step[]) =>
      recogniserOf([kept])(
        [{ kind: "field-changed", subject: "parts of multipart set kit", expected, found }],
        steps,
      );
    const [anvil, clamp, hinge] = ["1 anvil (anvil)", "9 clamp (clamp or lid)", "1 hinge (hinge)"];
    const all = [anvil, clamp, hinge].join(", ");
    it.each([
      { part: "anvil", expected: [clamp, hinge].join(", ") },
      { part: "clamp", expected: [anvil, hinge].join(", ") },
    ])("recognises $part among three", ({ part, expected }) => {
      expect(recognisedAs(expected, all, removing(part))).toEqual([kept.id]);
    });
    it.each([
      { what: "a changed quantity", found: all.replace("9 clamp", "1 clamp"), part: "anvil" },
      { what: "a lost variant", found: all.replace(" or lid", ""), part: "anvil" },
      { what: "another order", found: [clamp, anvil, hinge].join(", "), part: "anvil" },
      { what: "another part that is gone", found: [anvil, clamp].join(", "), part: "anvil" },
    ])("does not recognise it with $what", ({ found, part }) => {
      const expected = [clamp, hinge].join(", ");
      const isMoved = found.startsWith("9");
      const steps = removing(part);
      expect(recognisedAs(isMoved ? [hinge, clamp].join(", ") : expected, found, steps)).toEqual([
        undefined,
      ]);
    });
    it("does not recognise the last part, which can be removed", () => {
      expect(recognisedAs([anvil, clamp].join(", "), all, removing("hinge"))).toEqual([undefined]);
    });
  });
  it.each([
    { start: "field-changed-ae964a9c61", from: "1 clamp", to: "9 clamp" },
    { start: "duplicated-", from: "2 documents", to: "3 documents" },
  ])("compares the amounts of $start", ({ start, from, to }) => {
    const [fixed] = corpus().filter(({ id }) => id.startsWith(start));
    const kept: Case = { ...fixed, status: "open" };
    const more = kept.discrepancies.map((one) => ({ ...one, found: one.found.replace(from, to) }));
    expect(more).not.toEqual(kept.discrepancies);
    expect(recogniserOf([kept])(more, kept.minimal)).toEqual([undefined]);
  });
  describe("of a document that is saved twice", () => {
    const [fixed] = corpus().filter(({ id }) => id.startsWith("duplicated-"));
    const kept: Case = { ...fixed, status: "open" };
    const write: Step = {
      act: "write-document",
      model: "anvil",
      document: "guide 1",
      text: "Oil the parts",
    };
    const steps: Step[] = [
      { act: "open-attachments", model: "anvil" },
      { ...write, trouble: "answer-lost" },
      { act: "repeat", step: write },
    ];
    const recognisedAs = (subject: string, found: string) =>
      recogniserOf([kept])(
        [{ kind: "duplicated", subject, expected: "2 documents", found }],
        steps,
      );
    it("recognises one of a Model", () => {
      expect(recognisedAs("document guide 1 of anvil", "3 documents")).toEqual([kept.id]);
    });
    it.each([
      { what: "two copies more", subject: "document guide 1 of anvil", found: "4 documents" },
      { what: "one of another Model", subject: "document guide 1 of clamp", found: "3 documents" },
    ])("does not recognise $what", ({ subject, found }) => {
      expect(recognisedAs(subject, found)).toEqual([undefined]);
    });
  });
  it("tells the status of an answer", () => {
    const cases = corpus().filter(({ id }) => id.startsWith("request-unhandled"));
    const [one] = cases;
    const answered = one.discrepancies.map((each) => ({ ...each, found: "status 500" }));
    expect(recogniserOf(cases)(answered, one.minimal)).toEqual(answered.map(() => undefined));
  });
  it("asks for what went wrong around the steps of the case", () => {
    const [fixed] = corpus().filter(({ id }) => id === "page-disagrees-bd065cf13d");
    const one: Case = { ...fixed, status: "open" };
    const having = (trouble?: Trouble) =>
      one.minimal.map((step) => (step.trouble ? { ...step, trouble } : step));
    const known = (steps: Step[]) => recogniserOf([one])(one.discrepancies, steps);
    expect([known(one.minimal), known(having()), known(having("slow"))]).toEqual([
      [one.id],
      [undefined],
      [undefined],
    ]);
  });
  it.each(["describe-collection", "delete-several"])(
    "asks for the step that kept its user from the next one, %s",
    (act) => {
      const [fixed] = corpus().filter(
        ({ failure }) => failure.startsWith("step-impossible") && failure.includes(` ${act} `),
      );
      const one: Case = { ...fixed, status: "open" };
      const [open, cause, last] = one.minimal;
      const known = (...steps: Step[]) => recogniserOf([one])(one.discrepancies, steps);
      expect(known(open, cause, reload, last)).toEqual([one.id]);
      expect(known(open, cause, { ...last, trouble: "answer-lost" })).toEqual([one.id]);
      expect(known(open, last)).toEqual([undefined]);
      expect(known(open, { ...cause, trouble: "refused" }, last)).toEqual([undefined]);
    },
  );
  it("tells a look-up of what a colleague deleted from any other", () => {
    const cases = corpus().filter(({ id }) => id.startsWith("request-unhandled"));
    const [one] = cases;
    const expected = "a notice or a successful retry";
    const other = one.discrepancies.map((each) => ({ ...each, expected }));
    expect(recogniserOf(cases)(other, one.minimal)).toEqual(other.map(() => undefined));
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
  it("reads one that failed while its start was prepared", () => {
    expect(failureIn(JSON.stringify({ ...result, sequence: [] }))).toEqual({
      ...result,
      sequence: [],
    });
  });
  it("leaves nothing private in what will be repeated", () => {
    const sequence: Step[] = [{ act: "open-model", model: "someone@mail.example.org" }];
    expect(failureIn(JSON.stringify({ ...result, sequence }))?.sequence).toEqual([
      { act: "open-model", model: "[email]" },
    ]);
  });
  it.each([
    { name: "nothing found", text: JSON.stringify({ ...result, discrepancies: [] }) },
    { name: "no steps that were stored", text: JSON.stringify({ ...result, sequence: undefined }) },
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
    {
      reduction: { ...reduced, minimal: { sequence: [], discrepancies: [lost] } },
      code: 0,
      message: "reduced to no steps",
    },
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
