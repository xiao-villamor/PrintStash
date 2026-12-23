/**
 * A known finding lets a journey go on, so whatever it covers by mistake is a defect that nobody
 * hears of. Each entry must cover what was observed, and nothing beside it.
 */
import { describe, expect, it } from "vitest";
import type { Step } from "../e2e-real/explorer/domains";
import { covering, knownFindings, type Known } from "../e2e-real/explorer/known";
import type { Discrepancy } from "../e2e-real/observer/judge";

const coveredBy = (discrepancy: Discrepancy, recent: Step[]) =>
  covering(knownFindings(), discrepancy, recent)?.id;

describe("a refused tag that stays on the page", () => {
  const known: Known = {
    id: "refused-tag",
    reason: "",
    kind: "page-disagrees",
    subject: "^tags at /models/",
    after: [
      { act: "tag", trouble: "refused" },
      { act: "tag", trouble: "request-lost" },
    ],
  };
  const refused: Step = {
    act: "tag",
    model: "anvil",
    tags: ["petg", "spare"],
    tag: "draft",
    trouble: "refused",
  };
  const tags = (expected: string, found: string, subject = "tags at /models/1"): Discrepancy => ({
    kind: "page-disagrees",
    subject,
    expected,
    found,
  });
  const stays = tags("petg, spare", "draft, petg, spare");

  it.each<{ name: string; discrepancy: Discrepancy; step: Step }>([
    { name: "beside the others", discrepancy: stays, step: refused },
    {
      name: "alone",
      discrepancy: tags("nothing", "draft"),
      step: { ...refused, tags: [], trouble: "request-lost" },
    },
  ])("is known $name", ({ discrepancy, step }) => {
    expect(covering([known], discrepancy, [step])).toBe(known);
  });
  it.each<{ but: string; discrepancy: Discrepancy; recent: Step[] }>([
    {
      but: "a page without any tag",
      discrepancy: tags("petg, spare", "nothing"),
      recent: [refused],
    },
    {
      but: "a page with the new tag alone",
      discrepancy: tags("petg, spare", "draft"),
      recent: [refused],
    },
    { but: "a page without one tag", discrepancy: tags("petg, spare", "petg"), recent: [refused] },
    {
      but: "a tag shown twice",
      discrepancy: tags("petg, spare", "petg, petg, spare"),
      recent: [refused],
    },
    {
      but: "the new tag shown twice",
      discrepancy: tags("petg, spare", "draft, draft, petg, spare"),
      recent: [refused],
    },
    {
      but: "a tag that is stored and not shown",
      discrepancy: tags("draft, petg, spare", "petg, spare"),
      recent: [refused],
    },
    {
      but: "the page of another Model",
      discrepancy: tags("petg, spare", "draft, petg, spare", "tags at /models/2"),
      recent: [refused, { act: "open-library" }, { act: "open-model", model: "clamp" }],
    },
    {
      but: "a tag that was saved",
      discrepancy: stays,
      recent: [{ ...refused, trouble: "slow" }],
    },
  ])("does not explain $but", ({ discrepancy, recent }) => {
    expect(covering([known], discrepancy, recent)).toBeUndefined();
  });
});

describe("the page of a deleted collection", () => {
  const remove: Step = { act: "delete-collection", collection: "tools" };
  const page = (found: string, deleted = "tools"): Discrepancy => ({
    kind: "page-disagrees",
    subject: "page at /?type=all&c=tools&cid=1",
    expected: `another page, as ${deleted} is deleted`,
    found,
  });
  const told =
    "This collection may have moved, been deleted, or become unavailable to your account. Back to library Retry";

  it.each(["tools", "tools/small"])("is known for %s", (deleted) => {
    expect(coveredBy(page(told, deleted), [remove])).toBe("deleted-collection-stays-open");
  });
  it("is known without a button to try again", () => {
    const found = told.replace(" Retry", "");
    expect(coveredBy(page(found), [remove])).toBe("deleted-collection-stays-open");
  });
  it.each([
    { but: "a page that says nothing", discrepancy: page("still open") },
    { but: "a crash", discrepancy: page("Something went wrong. TypeError: x is undefined") },
    { but: "a crash beside it", discrepancy: page(`${told}; Something went wrong`) },
    { but: "an error of the server", discrepancy: page("Internal Server Error") },
    { but: "another collection", discrepancy: page(told, "toolshed") },
  ])("does not explain $but", ({ discrepancy }) => {
    expect(coveredBy(discrepancy, [remove])).toBeUndefined();
  });
});

describe("a slow deletion", () => {
  const remove: Step = { act: "delete", model: "anvil", trouble: "slow" };
  const seen = (found: string, deleted = "anvil"): Discrepancy => ({
    kind: "needless-error",
    subject: "GET /api/v1/models/1",
    expected: `no error, as ${deleted} is deleted`,
    found,
  });
  const told = "404Model not foundThis model doesn’t exist or has been deleted.Back to Library";

  it("is known to say that the Model does not exist", () => {
    expect(coveredBy(seen(told), [remove])).toBe("slow-deletion-shows-not-found");
  });
  it.each([
    { but: "another error", discrepancy: seen("Deleting failed. Database is locked") },
    { but: "another error beside it", discrepancy: seen(`${told}; Database is locked`) },
    { but: "another Model", discrepancy: seen(told, "anvil 2") },
  ])("does not explain $but", ({ discrepancy }) => {
    expect(coveredBy(discrepancy, [remove])).toBeUndefined();
  });
});

describe("a name that the sidebar keeps", () => {
  const stale: Known = {
    id: "stale",
    reason: "",
    kind: "page-disagrees",
    subject: "^tree at ",
    after: [{ act: "rename" }],
  };
  const rename: Step = { act: "rename", model: "anvil", to: "bolt" };
  const tree = (expected: string, found: string): Discrepancy => ({
    kind: "page-disagrees",
    subject: "tree at /",
    expected,
    found,
  });

  it("is covered if the new name is stored", () => {
    expect(covering([stale], tree("bolt, tools", "anvil, tools"), [rename])).toBe(stale);
  });
  it("is not covered if it lacks a name that was never changed", () => {
    const refused: Step = { ...rename, trouble: "refused" };
    expect(covering([stale], tree("anvil, tools", "tools"), [refused])).toBeUndefined();
  });
});

describe("each known finding", () => {
  it("names its text if it is not about a list", () => {
    const texts = knownFindings().filter(({ subject }) => !subject.startsWith("^tags at "));
    expect(texts.filter(({ found }) => !found)).toEqual([]);
  });
  it("covers the filament of a cancelled print only while it is unknown", () => {
    const shown = {
      kind: "field-changed" as const,
      subject: "filament of cancelled print of wedge.gcode on Voron",
      expected: "0.03 g",
      found: "unknown",
    };
    const completed = { ...shown, subject: "filament of print of wedge.gcode on Voron" };
    expect(
      [shown, { ...shown, found: "0.09 g" }, completed].map((one) => coveredBy(one, [])),
    ).toEqual(["print-cancelled-here-keeps-no-filament", undefined, undefined]);
  });
});
