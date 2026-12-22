/**
 * Whether two discrepancies are the same failure decides what the reducer may throw away. Too
 * strict and it cannot shorten anything. Too loose and it gives back another defect.
 */
import { describe, expect, it } from "vitest";
import type { Finding } from "../e2e-real/explorer/journey";
import type { Step } from "../e2e-real/explorer/offers";
import { failureOf, failuresOf } from "../e2e-real/explorer/same";

type Seen = { finding: Finding; steps: Step[] };
const seen = (
  kind: Finding["kind"],
  subject: string,
  expected: string,
  found: string,
  ...steps: Step[]
): Seen => ({ finding: { kind, subject, expected, found }, steps });
const failure = ({ finding, steps }: Seen) => failureOf(finding, steps);

const reload: Step = { act: "reload" };
const note = (model: string, text: string): Step => ({ act: "describe", model, text });
const rename = (model: string, to: string): Step => ({ act: "rename", model, to });
const add = (model: string): Step => ({ act: "upload", model, collection: null, files: [] });
const missing = (model: string, found: string, step: Step) =>
  seen("missing", `Model ${model}`, "in the Library", found, step);
const field = (name: string, expected: string, found: string, ...steps: Step[]) =>
  seen("field-changed", name, expected, found, ...steps);
const page = (subject: string, expected: string, found: string, ...steps: Step[]) =>
  seen("page-disagrees", subject, expected, found, ...steps);
const half = (...parts: string[]) =>
  seen("half-applied", "the last actions", "all of it or none of it", parts.join("; "), add("a"));

describe("failureOf", () => {
  it.each<{ name: string; one: Seen; other: Seen }>([
    {
      name: "another Model",
      one: missing("hinge 3", "nowhere", add("hinge 3")),
      other: missing("lid 9", "nowhere", add("lid 9")),
    },
    {
      name: "an older value that stayed",
      one: field("description of a", '"new"', '"old"', note("a", "old"), note("a", "new")),
      other: field("description of b", '"text"', '""', note("b", "text")),
    },
    {
      name: "another address of the same page",
      one: page("tree at /models/3", "bolt", "anvil"),
      other: page("tree at /models/14", "gear, nut", "gear, lid"),
    },
    {
      name: "another collection",
      one: page("total at /?c=tools", "1", "2"),
      other: page("total at /", "4", "7"),
    },
    {
      name: "another number of entries",
      one: page("cards at /", "a, b", "a"),
      other: page("cards at /", "a, b, c, d", "c"),
    },
    {
      name: "another request identity",
      one: seen("request-unhandled", "PATCH /api/v1/models/3", "a notice", "status 500"),
      other: seen("request-unhandled", "PATCH /api/v1/models/88", "a notice", "status 500"),
    },
    {
      name: "the same Model under another name",
      one: seen(
        "step-impossible",
        "rename at /models/1",
        "the step can be done",
        "locator.click: Timeout 15000ms exceeded. Call log: - waiting for getByRole('button', { name: 'Rename anvil' }) - 1 × waiting",
        rename("anvil", "bolt"),
      ),
      other: seen(
        "step-impossible",
        "rename at /models/2",
        "the step can be done",
        "locator.click: Timeout 15000ms exceeded. Call log: - waiting for getByRole('button', { name: 'Rename nut 4' }) - 7 × waiting",
        rename("anvil", "nut 4"),
        rename("nut 4", "lid"),
      ),
    },
    {
      name: "another deleted collection that stays open",
      one: page("page at /?c=tools", "another page, as tools is deleted", "still open", {
        act: "delete-collection",
        collection: "tools",
      }),
      other: page("page at /?c=shelf-9", "another page, as shelf 9 is deleted", "still open", {
        act: "delete-collection",
        collection: "shelf 9",
      }),
    },
    {
      name: "other names in half a change",
      one: half("missing Model a: in the Library → nowhere"),
      other: half(
        "missing Model a: in the Library → nowhere",
        "missing Model a: in the Library → nowhere",
      ),
    },
  ])("is the same for $name", ({ one, other }) => {
    expect(failure(one)).toBe(failure(other));
  });

  it.each<{ name: string; one: Seen; other: Seen }>([
    {
      name: "another rule",
      one: missing("a", "nowhere", add("a")),
      other: seen("duplicated", "Model a", "in the Library", "nowhere", add("a")),
    },
    {
      name: "another kind of thing",
      one: missing("a", "nowhere", add("a")),
      other: seen("missing", "collection a", "in the Library", "nowhere", add("a")),
    },
    {
      name: "a Model in Trash instead of nowhere",
      one: missing("a", "nowhere", add("a")),
      other: missing("a", "in Trash", add("a")),
    },
    {
      name: "a Model that nobody touched",
      one: missing("a", "nowhere", add("a")),
      other: missing("a", "nowhere", add("b")),
    },
    {
      name: "a Model whose name only begins like the one of the step",
      one: missing("lid 1", "nowhere", add("lid 1")),
      other: missing("lid 12", "nowhere", add("lid 1")),
    },
    {
      name: "another field",
      one: field("description of a", '"new"', '""', note("a", "new")),
      other: field("name of a", '"new"', '""', note("a", "new")),
    },
    {
      name: "a value damaged by another action",
      one: field("description of a", '"new"', '""', note("a", "new")),
      other: field("description of b", '"new"', '""', note("a", "new"), rename("a", "b")),
    },
    {
      name: "a value that nobody gave",
      one: field("description of a", '"new"', '"old"', note("a", "old"), note("a", "new")),
      other: field("description of a", '"new"', '"ne"', note("a", "old"), note("a", "naw")),
    },
    {
      name: "a count in the other direction",
      one: page("total at /", "3", "4"),
      other: page("total at /", "3", "2"),
    },
    {
      name: "entries that are left over instead of absent",
      one: page("tree at /", "a, b", "a"),
      other: page("tree at /", "a", "a, b"),
    },
    {
      name: "an entry shown twice",
      one: page("cards at /", "a", "a, a"),
      other: page("cards at /", "a", "a, b"),
    },
    {
      name: "a filtered page",
      one: page("cards at /", "a, b", "a"),
      other: page("cards at /?favorites=true", "a, b", "a"),
    },
    {
      name: "another status",
      one: seen("request-unhandled", "GET /api/v1/models", "a notice", "net::ERR_FAILED"),
      other: seen("request-unhandled", "GET /api/v1/models", "a notice", "status 500"),
    },
    {
      name: "a larger part of a change",
      one: half("missing Model a: in the Library → nowhere"),
      other: half(
        "missing Model a: in the Library → nowhere",
        "unexpected collection b: not in the Library → in the Library",
      ),
    },
  ])("is different for $name", ({ one, other }) => {
    expect(failure(one)).not.toBe(failure(other));
  });

  describe("for a step that could not be done", () => {
    const opening = (model: string, ...before: Step[]) => {
      const steps: Step[] = [...before, { act: "open-model", model }];
      const [subject, expected, found] = ["open-model at /", "it can be done", "Timeout exceeded."];
      return failureOf({ kind: "step-impossible", subject, expected, found }, steps);
    };
    const made = opening("hinge 1", add("hinge 1"));
    it.each<{ name: string; other: string }>([
      { name: "another Model that was made", other: opening("lid 4", reload, add("lid 4")) },
      {
        name: "one that was made and then renamed",
        other: opening("lid 4", add("nut 2"), rename("nut 2", "lid 4")),
      },
      {
        name: "one whose upload had to be repeated",
        other: opening("lid 4", {
          act: "repeat",
          step: { act: "upload", model: "lid 4", collection: null, files: [] },
        }),
      },
    ])("is the same for $name", ({ other }) => {
      expect(other).toBe(made);
    });
    it.each<{ name: string; other: string }>([
      { name: "a Model that nothing made", other: opening("hinge 1") },
      {
        name: "a Model whose upload never arrived",
        other: opening("hinge 1", { ...add("hinge 1"), trouble: "request-lost" }),
      },
      { name: "a Model that was there before", other: opening("anvil", add("hinge 1")) },
    ])("is different for $name", ({ other }) => {
      expect(other).not.toBe(made);
    });
  });

  it("does not take part of a longer text for an earlier value", () => {
    const steps = [note("a", "Print 12 of these")];
    expect(failure(field("description of a", '"x"', '"Print 12 of these"', ...steps))).toContain(
      "an earlier value",
    );
    expect(failure(field("description of a", '"x"', '"Print 1"', ...steps))).toContain(
      "nobody gave",
    );
  });
});

describe("failuresOf", () => {
  it("counts the same failure of two Models once", () => {
    const [one, other] = [missing("a", "nowhere", reload), missing("b", "nowhere", reload)];
    expect(failuresOf([one.finding, other.finding], [reload])).toHaveLength(1);
  });
});
