/**
 * Whether two discrepancies are the same failure decides what the reducer may throw away. Too
 * strict and it cannot shorten anything. Too loose and it gives back another defect.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Bare, Step } from "../e2e-real/explorer/domains";
import type { Finding } from "../e2e-real/explorer/journey";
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
const byColleague = (step: Bare): Step => ({ act: "colleague", step });
const note = (model: string, text: string): Bare => ({ act: "describe", model, text });
const rename = (model: string, to: string): Bare => ({ act: "rename", model, to });
const add = (model: string): Step => ({ act: "upload", model, collection: null, files: [] });
const create = (collection: string): Bare => ({
  act: "create-collection",
  collection,
  taken: false,
});
const moved = (from: string, to: string): Step => ({ act: "move", model: "a", from, to });
const overtaken = (step: Bare): Step => ({ ...step, trouble: "overtaken" });
const remove = (model: string): Step => ({ act: "delete", model });
const withFile: Step = {
  act: "upload",
  model: "a",
  collection: null,
  files: [{ name: "a.gcode", sha256: "" }],
};
const bothDeleted: Step = {
  act: "delete-several",
  models: ["a"],
  collections: ["t"],
  from: null,
};
const noted = "description at /models/1";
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
    ...[
      ["timed out after 31.2 s", "timed out after 30.7 s"],
      ["HTTP request 3 of 7 failed", "HTTP request 4 of 9 failed"],
      ["the G-code 3 is broken", "the G-code 4 is broken"],
      ["left over (12)", "left over (14)"],
      ["500 files are missing", "404 files are missing"],
    ].map(([one, other]) => ({
      name: `another amount in ${one}`,
      one: seen("work-failed", "render", "completed", one, reload),
      other: seen("work-failed", "render", "completed", other, reload),
    })),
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
      name: "a note from before the last two",
      one: page(noted, "z", "x", note("a", "x"), note("a", "y"), note("a", "z")),
      other: page(noted, "y", "x", note("a", "x"), note("a", "y")),
    },
    {
      name: "a Model that was only looked at",
      one: page("cards at /", "a, b", "b", { act: "open-model", model: "a" }, reload),
      other: page("cards at /", "a, b", "b", reload),
    },
    {
      name: "a text that the user only searched for",
      one: seen(
        "console-error",
        "browser",
        "no",
        "no hinge",
        { act: "search", text: "hinge" },
        reload,
      ),
      other: seen("console-error", "browser", "no", "no hinge", reload),
    },
    {
      name: "a Model that was moved instead of described",
      one: page(
        "cards at /",
        "a, b",
        "b",
        { act: "move", model: "a", from: null, to: "t" },
        reload,
      ),
      other: page("cards at /", "a, b", "b", note("a", "x"), reload),
    },
    {
      name: "a Model whose new name was refused",
      one: page("cards at /", "a, b", "b", { ...rename("a", "c"), trouble: "refused" }, reload),
      other: page("cards at /", "a, b", "b", note("a", "x"), reload),
    },
    {
      name: "another temporary directory",
      one: seen("work-failed", "scan", "completed", "no /w/installation-Ab1xYz/a.log"),
      other: seen("work-failed", "scan", "completed", "no /w/installation-qRs9Tu/a.log"),
    },
    {
      name: "other names in half a change",
      one: half("missing Model a: in the Library → nowhere"),
      other: half(
        "missing Model a: in the Library → nowhere",
        "missing Model a: in the Library → nowhere",
      ),
    },
    {
      name: "a folder with another count that is too high in the same way",
      one: page("folder counts at /", "t 1, u 2", "t 2, u 2", create("t")),
      other: page("folder counts at /", "small box 3", "small box 7", create("small box")),
    },
    {
      name: "a nested collection as the page writes its path",
      one: page("collection at /models/1", "t/u", "t / v", moved("t/v", "t/u")),
      other: page("collection at /models/1", "t", "v", moved("v", "t")),
    },
    {
      name: "several other Models",
      one: missing("a", "nowhere", { act: "restore-several", models: ["a", "b"] }),
      other: missing("d", "nowhere", { act: "restore-several", models: ["c", "d"] }),
    },
    {
      name: "a field of another file",
      one: field("status of file a.gcode of a", '"known_good"', '""', withFile),
      other: field("status of file b 2.gcode of b 2", '"known_good"', '""', {
        ...withFile,
        model: "b 2",
        files: [{ name: "b 2.gcode", sha256: "" }],
      }),
    },
    {
      name: "a field of another collection",
      one: field("description of collection t", '"x"', '""', create("t")),
      other: field("description of collection small box", '"x"', '""', create("small box")),
    },
    {
      name: "a page that never settles at another Model",
      one: seen("page-never-settles", "page at /models/1", "ends", "GET /api/v1/models/1 waits"),
      other: seen("page-never-settles", "page at /models/9", "ends", "GET /api/v1/models/9 waits"),
    },
    {
      name: "a Model that a colleague changed instead of the user",
      one: page("cards at /", "a, b", "b", byColleague(note("a", "x")), reload),
      other: page("cards at /", "a, b", "b", note("a", "x"), reload),
    },
    {
      name: "what the user wrote over the change of a colleague",
      one: field("description of a", '"By a colleague"', '""', overtaken(rename("a", "b"))),
      other: field("description of a", '"mine"', '""', note("a", "mine"), rename("a", "b")),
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
      name: "a file of a Model that nobody touched",
      one: field("status of file a.gcode of a", '"known_good"', '""', withFile),
      other: field("status of file z.gcode of z", '"known_good"', '""', withFile),
    },
    {
      name: "a collection that nobody touched",
      one: field("description of collection t", '"x"', '""', create("t")),
      other: field("description of collection u", '"x"', '""', create("t")),
    },
    {
      name: "a selected collection instead of a selected Model",
      one: page("tree at /", "a, t", "t", bothDeleted),
      other: page("tree at /", "a, t", "a", bothDeleted),
    },
    {
      name: "another field of a file",
      one: field("status of file a.gcode of a", '"known_good"', '""', withFile),
      other: field("notes of file a.gcode of a", '"known_good"', '""', withFile),
    },
    {
      name: "a field of a collection instead of a Model",
      one: field("tags of collection a", '"x"', '""', create("a")),
      other: field("tags of a", '"x"', '""', add("a")),
    },
    {
      name: "a page that waits for something else",
      one: seen("page-never-settles", "page at /models/1", "ends", "GET /api/v1/models/1 waits"),
      other: seen("page-never-settles", "page at /models/1", "ends", "GET /api/v1/tags waits"),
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
    {
      name: "a note that was written on another Model",
      one: field("description of a", '"new"', '""', note("a", "new")),
      other: field("description of b", '""', '"new"', note("a", "new")),
    },
    {
      name: "a Model whose name only ends like the one of the step",
      one: missing("arm", "nowhere", add("arm")),
      other: missing("robot arm", "nowhere", add("arm")),
    },
    {
      name: "a list that lacks an old folder instead of the new one",
      one: page("tree at /", "shelf 2, tools", "tools", create("shelf 2")),
      other: page("tree at /", "shelf 2, tools", "shelf 2", create("shelf 2")),
    },
    {
      name: "a card of nobody instead of the deleted one",
      one: page("cards at /", "b", "a, b", remove("a")),
      other: page("cards at /", "b", "b, c", remove("a")),
    },
    {
      name: "a card that was changed before instead of the deleted one",
      one: page("cards at /", "b", "a, b", note("c", "new"), remove("a")),
      other: page("cards at /", "b", "b, c", note("c", "new"), remove("a")),
    },
    {
      name: "the name of another Model instead of the old one",
      one: page("name at /models/1", "b", "a", note("c", "new"), rename("a", "b"), reload),
      other: page("name at /models/1", "b", "c", note("c", "new"), rename("a", "b"), reload),
    },
    {
      name: "an old name in a list instead of another Model",
      one: page("cards at /", "b", "a", note("c", "new"), rename("a", "b"), reload),
      other: page("cards at /", "b", "c", note("c", "new"), rename("a", "b"), reload),
    },
    {
      name: "two notes that are gone instead of the old one",
      one: page("description at /models/1", "new", "old", note("a", "old"), note("a", "new")),
      other: page("description at /models/1", "new", "nothing", note("a", "old"), note("a", "new")),
    },
    {
      name: "the note of another Model instead of the old one",
      one: page(noted, "new", "x", note("a", "x"), note("a", "new")),
      other: page(noted, "new", "x", note("b", "x"), note("a", "new")),
    },
    {
      name: "a refused note that the page shows",
      one: page(noted, "nothing", "x", { ...note("a", "x"), trouble: "refused" }),
      other: page(noted, "nothing", "x", note("a", "x")),
    },
    {
      name: "a card that nobody changed instead of one changed before",
      one: page("cards at /", "a, b", "b", note("a", "x"), reload),
      other: page("cards at /", "a, b", "a", note("a", "x"), reload),
    },
    {
      name: "a file of another Model",
      one: seen("missing", "file a.gcode of a", "#", "no such file", withFile),
      other: seen("missing", "file a.gcode of b", "#", "no such file", withFile),
    },
    ...[
      ["Request failed: HTTP 500", "Request failed: HTTP 404"],
      ["HTTP/1.1 502 Bad Gateway", "HTTP/1.1 503 Bad Gateway"],
      ["the server responded (500)", "the server responded (404)"],
      ["status code: 500", "status code: 404"],
      ["exited with code 1", "exited with code 139"],
      ["exit status 1", "exit status 2"],
      ["exited with 1", "exited with 2"],
      ["returned code -9", "returned code -11"],
      ["died with signal 9", "died with signal 11"],
      ["[Errno 28] failed", "[Errno 13] failed"],
    ].map(([one, other]) => ({
      name: `${other} instead of ${one}`,
      one: seen("work-failed", "render", "completed", one, reload),
      other: seen("work-failed", "render", "completed", other, reload),
    })),
    {
      name: "another answer of the API",
      one: seen("api-error", "public API", "an answer", "/api/v1/models answered 404"),
      other: seen("api-error", "public API", "an answer", "/api/v1/models answered 500"),
    },
    {
      name: "another entry shown twice",
      one: page("cards at /", "a, b", "a, a, b", add("a")),
      other: page("cards at /", "a, b", "a, b, b", add("a")),
    },
    {
      name: "a Model that is named like the first half of another",
      one: page("cards at /", "gear, small 3", "gear, gear, small 3", add("gear, small 3")),
      other: page("cards at /", "lid 3", "lid 3, lid 3", add("lid 3")),
    },
    {
      name: "another status of the same request",
      one: seen("request-unhandled", "GET /api/v1/models/3", "a notice", "status 404"),
      other: seen("request-unhandled", "GET /api/v1/models/3", "a notice", "status 500"),
    },
    {
      name: "another React error",
      one: seen("page-error", "browser", "no error", "Minified React error #185; visit"),
      other: seen("page-error", "browser", "no error", "Minified React error #418; visit"),
    },
    {
      name: "a folder whose count is too low instead of too high",
      one: page("folder counts at /", "t 2", "t 3", create("t")),
      other: page("folder counts at /", "t 2", "t 1", create("t")),
    },
    {
      name: "a folder that is not there instead of a wrong count",
      one: page("folder counts at /", "t 2, u 1", "u 1", create("t")),
      other: page("folder counts at /", "t 2, u 1", "t 1, u 1", create("t")),
    },
    {
      name: "a count of another folder than the new one",
      one: page("folder counts at /", "t 2, u 1", "t 3, u 1", create("t")),
      other: page("folder counts at /", "t 2, u 1", "t 2, u 2", create("t")),
    },
    {
      name: "a nested collection with the same last name",
      one: page("collection at /models/1", "t/u", "v / u", moved("v/u", "t/u")),
      other: page("collection at /models/1", "t/u", "w / u", moved("v/u", "t/u")),
    },
    {
      name: "a lost change of the colleague instead of an old value",
      one: page("tags at /models/1", "urgent", "nothing", overtaken(note("a", "x"))),
      other: page("tags at /models/1", "petg", "nothing", overtaken(note("a", "x"))),
    },
  ])("is different for $name", ({ one, other }) => {
    expect(failure(one)).not.toBe(failure(other));
  });

  it("takes the collection that a Model left for an earlier value", () => {
    const place = "collection at /models/1";
    const move = (from: string | null, to: string): Step => ({ act: "move", model: "a", from, to });
    expect(failure(page(place, "spares", "tools", move("tools", "spares")))).toBe(
      failure(page(place, "spares", "nothing", move(null, "spares"))),
    );
  });

  describe("for a step that could not be done", () => {
    const failing = (last: Step, before: Step[], found = "Timeout exceeded.") =>
      failureOf(
        { kind: "step-impossible", subject: `${last.act} at /`, expected: "it can be done", found },
        [...before, last],
      );
    const opening = (model: string, ...before: Step[]) =>
      failing({ act: "open-model", model }, before);
    const entering = (collection: string, ...before: Step[]) =>
      failing({ act: "open-collection", collection }, before);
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

    it("follows a collection back through its renames", () => {
      const renamed: Step = { act: "rename-collection", collection: "shelf 2", to: "shelf 3" };
      expect(entering("shelf 3/a", create("shelf 2/a"), renamed)).toBe(
        entering("shelf 7", create("shelf 7")),
      );
    });

    it("does not count a collection whose creation was refused", () => {
      expect(entering("shelf 2", { ...create("shelf 2"), trouble: "refused" })).not.toBe(
        entering("shelf 2", create("shelf 2")),
      );
    });

    it("tells a control that is not there from one that is covered", () => {
      const log = "Timeout 9ms exceeded. Call log: - waiting for getByRole('button')";
      const covered = `${log} - locator resolved to <button>Go</button> - <div></div> intercepts`;
      expect(failing(reload, [], log)).not.toBe(failing(reload, [], covered));
    });
  });

  it("does not take part of a longer text for an earlier value", () => {
    const steps = [note("a", "Print 12 of these"), note("a", "x")];
    const found = (text: string) =>
      failure(field("description of a", '"x"', `"${text}"`, ...steps));
    expect(found("Print 12 of these")).toContain("an earlier value");
    expect(found("Print 1")).toContain("nothing that was changed");
  });
});

describe("failuresOf", () => {
  it("counts the same failure of two Models once", () => {
    const [one, other] = [missing("a", "nowhere", reload), missing("b", "nowhere", reload)];
    expect(failuresOf([one.finding, other.finding], [reload])).toHaveLength(1);
  });
});
