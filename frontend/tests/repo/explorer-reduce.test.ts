/**
 * The reducer must give back a journey that a person can trust: shorter, ending in the same
 * failure every time, and never a different failure that was easier to reach. A fake product
 * stands in for the browser, so that each rule is checked without one.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { Bare, Place, Step } from "../e2e-real/explorer/domains";
import { artifact } from "../e2e-real/explorer/files";
import type { Finding } from "../e2e-real/explorer/journey";
import { intentOf, offersFor } from "../e2e-real/explorer/offers";
import { reduce, TIMES, type Failure } from "../e2e-real/explorer/reduce";
import type { Attempt } from "../e2e-real/explorer/scenes";
import { walk } from "../e2e-real/explorer/shorter";
import { results, type Details, type World } from "../e2e-real/observer/world";

const look: Step = { act: "reload" };
const tag: Step = { act: "tag", model: "anvil", tags: [], tag: "petg" };
const favorite: Step = { act: "favorite", model: "anvil", on: true };
const describeStep: Step = { act: "describe", model: "anvil", text: "Print 9 of these" };
const opened: Step = { act: "open-model", model: "anvil" };
const lost: Finding = {
  kind: "field-changed",
  subject: "description of anvil",
  expected: '"Print 9 of these"',
  found: '""',
};
const stale: Finding = {
  kind: "page-disagrees",
  subject: "tree at /",
  expected: "anvil",
  found: "wedge",
};
const has = (sequence: Step[], ...acts: Step["act"][]) =>
  acts.every((act) => sequence.some((step) => step.act === act));

const details = (name: string): Details => ({
  name,
  description: "",
  tags: [],
  collection: null,
  favorite: false,
});

type Where = "reset" | "new";
type Product = (sequence: Step[], where: Where, attempt: number) => Finding[] | "no answer";

function fake(product: Product, { budget = 1_000 } = {}) {
  const played: { sequence: Step[]; where: Where }[] = [];
  return {
    played,
    msLeft: () => budget - played.reduce((sum, { sequence }) => sum + sequence.length, 0),
    play: async (sequence: Step[], where: Where): Promise<Attempt> => {
      played.push({ sequence, where });
      const discrepancies = product(sequence, where, played.length);
      if (discrepancies === "no answer")
        return { end: "inconclusive", taken: [], reason: "unreachable" };
      if (!discrepancies.length) return { end: "agrees", taken: sequence };
      return { end: "found", taken: sequence, discrepancies, besides: [], said: [] };
    },
  };
}
const from = (sequence: Step[], ...discrepancies: Finding[]): Failure => ({
  sequence,
  discrepancies,
});

const needsTag: Product = (sequence) => (has(sequence, "tag", "describe") ? [lost] : []);
const long = [look, opened, favorite, look, tag, look, favorite, look, describeStep];

describe("reduce", () => {
  it("keeps only the steps that the failure needs", async () => {
    const reduction = await reduce(from(long, lost), fake(needsTag));
    expect(reduction).toMatchObject({
      end: "reduced",
      minimal: { sequence: [tag, describeStep], discrepancies: [lost] },
      shown: TIMES,
      finished: true,
      others: [],
    });
  });

  describe("with a failure while the start is prepared", () => {
    const early = (attempt: number): Attempt | null =>
      attempt % 2
        ? { end: "found", taken: [], discrepancies: [stale], besides: [], said: [] }
        : null;
    it("repeats a journey that it kept from its steps", async () => {
      const product = fake(needsTag);
      let attempts = 0;
      const reduction = await reduce(from(long, lost), {
        msLeft: () => 1_000,
        play: async (sequence, where) => early(++attempts) ?? product.play(sequence, where),
      });
      expect(reduction).toMatchObject({
        end: "reduced",
        minimal: { sequence: [tag, describeStep] },
        shown: TIMES,
        others: [{ sequence: [], discrepancies: [stale] }],
      });
      expect(reduction.inconclusive[0]).toContain("before the first step: page-disagrees");
    });
    it("gives no verdict on the steps if it always comes first", async () => {
      const always = async (): Promise<Attempt> => early(1)!;
      const reduction = await reduce(from(long, lost), { play: always, msLeft: () => 1_000 });
      expect(reduction).toMatchObject({ end: "no verdict", others: [{ sequence: [] }] });
    });
    it("confirms one that has no steps of its own", async () => {
      const reduction = await reduce(
        from([], stale),
        fake(() => [stale]),
      );
      expect(reduction).toMatchObject({
        end: "reduced",
        minimal: { sequence: [], discrepancies: [stale] },
        shown: TIMES,
        finished: true,
      });
    });
    it("calls one unstable that only came once", async () => {
      const once = fake((_sequence, _where, attempt) => (attempt === 1 ? [stale] : []));
      expect(await reduce(from([], stale), once)).toMatchObject({ end: "unstable", shown: 1 });
    });
  });

  it("reduces the Library that stays on a deleted collection from five steps to two", async () => {
    const enter: Step = { act: "open-collection", collection: "tools" };
    const remove: Step = { act: "delete-collection", collection: "tools" };
    const stays: Finding = {
      kind: "page-disagrees",
      subject: "page at /?c=tools",
      expected: "another page, as tools is deleted",
      found: "still open",
    };
    const product: Product = (sequence) => {
      const [last, before] = sequence.toReversed();
      return last === remove && before?.act === "open-collection" ? [stays] : [];
    };
    const sequence: Step[] = [
      opened,
      { act: "open-trash" },
      { act: "open-library" },
      enter,
      remove,
    ];
    const reduction = await reduce(from(sequence, stays), fake(product));
    expect(reduction).toMatchObject({ minimal: { sequence: [enter, remove] }, shown: TIMES });
  });

  it("removes two steps that can only go together, with one between them that stays", async () => {
    const off: Step = { act: "favorite", model: "anvil", on: false };
    const balanced: Product = (sequence) => {
      const count = (on: boolean) =>
        sequence.filter((step) => step.act === "favorite" && step.on === on).length;
      return has(sequence, "tag", "describe") && count(true) === count(false) ? [lost] : [];
    };
    const reduction = await reduce(from([favorite, tag, off, describeStep], lost), fake(balanced));
    expect(reduction).toMatchObject({ minimal: { sequence: [tag, describeStep] } });
  });

  it("removes a trouble that the failure does not need", async () => {
    const sequence: Step[] = [tag, { ...describeStep, trouble: "slow" }];
    const reduction = await reduce(from(sequence, lost), fake(needsTag));
    expect(reduction).toHaveProperty("minimal.sequence", [tag, describeStep]);
  });

  it("keeps a trouble that the failure needs", async () => {
    const twice: Step = { ...describeStep, trouble: "double" };
    const product: Product = (sequence) =>
      sequence.some(({ trouble }) => trouble === "double") ? [lost] : [];
    const reduction = await reduce(from([look, twice], lost), fake(product));
    expect(reduction).toMatchObject({ minimal: { sequence: [twice] } });
  });

  describe("with steps of a colleague", () => {
    const theirs = (step: Bare): Step => ({ act: "colleague", step });
    const theirTag = theirs({ act: "tag", model: "anvil", tags: [], tag: "urgent" });
    const theirNote = theirs({ act: "describe", model: "clamp", text: "By a colleague" });
    const tagged = (sequence: Step[]) => sequence.some((step) => step === theirTag);

    it("keeps the one that the failure needs", async () => {
      const product: Product = (sequence) =>
        tagged(sequence) && has(sequence, "describe") ? [lost] : [];
      const journey = [look, theirNote, opened, theirTag, look, describeStep];
      const reduction = await reduce(from(journey, lost), fake(product));
      expect(reduction).toMatchObject({ end: "reduced", shown: TIMES, finished: true });
      expect(reduction).toHaveProperty("minimal.sequence", [theirTag, describeStep]);
    });

    it("removes them all when the user is enough", async () => {
      const journey = [theirTag, tag, theirNote, describeStep];
      const reduction = await reduce(from(journey, lost), fake(needsTag));
      expect(reduction).toHaveProperty("minimal.sequence", [tag, describeStep]);
    });

    it("keeps a colleague who has to change the Model at the same time", async () => {
      const overtaken: Step = { ...describeStep, trouble: "overtaken" };
      const product: Product = (sequence) =>
        sequence.some(({ trouble }) => trouble === "overtaken") ? [lost] : [];
      const reduction = await reduce(from([theirTag, look, overtaken], lost), fake(product));
      expect(reduction).toHaveProperty("minimal.sequence", [overtaken]);
    });
  });

  it("does not accept a shorter journey that fails for another reason", async () => {
    const product: Product = (sequence) => {
      if (needsTag(sequence, "reset", 0).length) return [lost];
      return has(sequence, "describe") ? [stale] : [];
    };
    const reduction = await reduce(from(long, lost), fake(product));
    expect(reduction).toMatchObject({
      minimal: { sequence: [tag, describeStep] },
      others: [{ sequence: [describeStep], discrepancies: [stale] }],
    });
  });

  it("returns apart what the original showed besides the failure", async () => {
    const product: Product = (sequence) => {
      if (!has(sequence, "tag", "describe")) return [];
      return has(sequence, "favorite") ? [lost, stale] : [lost];
    };
    const reduction = await reduce(from(long, lost, stale), fake(product));
    expect(reduction).toMatchObject({
      minimal: { sequence: [tag, describeStep] },
      others: [{ discrepancies: [lost, stale] }],
    });
  });

  it.each([
    { shown: 0, fails: [] },
    { shown: 1, fails: [3] },
    { shown: 2, fails: [1, 3] },
  ])("does not reduce a journey that failed $shown of 3 times", async ({ shown, fails }) => {
    const product = fake((_sequence, _where, attempt) => (fails.includes(attempt) ? [lost] : []));
    expect(await reduce(from(long, lost), product)).toMatchObject({ end: "unstable", shown });
    expect(product.played).toHaveLength(TIMES);
  });

  it("does not count another failure as a repetition of the original", async () => {
    const reduction = await reduce(
      from(long, lost),
      fake(() => [stale]),
    );
    expect(reduction).toMatchObject({
      end: "unstable",
      shown: 0,
      others: [{ sequence: long, discrepancies: [stale] }],
    });
  });

  it.each<{ name: string; instead: Finding[] }>([
    { name: "does not fail", instead: [] },
    { name: "fails for another reason", instead: [stale] },
  ])("reduces the longer journey again when the shortest $name when new", async ({ instead }) => {
    const product: Product = (sequence, where) => {
      if (!has(sequence, "describe")) return [];
      return where === "reset" || has(sequence, "tag") ? [lost] : instead;
    };
    const reduction = await reduce(from([look, tag, look, describeStep], lost), fake(product));
    expect(reduction).toMatchObject({ end: "reduced", shown: TIMES });
    expect(reduction).toHaveProperty("minimal.sequence", [tag, describeStep]);
  });

  it("does not go back when the time is over", async () => {
    const product = fake((_sequence, where) => (where === "reset" ? [lost] : []));
    const confirming = () => product.played.filter(({ where }) => where === "new");
    const msLeft = () => (confirming().length ? 0 : 1_000);
    const reduction = await reduce(from(long, lost), { ...product, msLeft });
    expect(reduction).toMatchObject({ end: "reduced", shown: 0 });
    expect(confirming()).toHaveLength(1);
  });

  it("stops without a verdict when new installations do not start", async () => {
    const product = fake((sequence, where, attempt) =>
      where === "new" ? "no answer" : needsTag(sequence, where, attempt),
    );
    const reduction = await reduce(from(long, lost), product);
    expect(reduction).toMatchObject({ end: "no verdict", reason: "not confirmed, unreachable" });
    expect(product.played.filter(({ where }) => where === "new")).toHaveLength(2);
  });

  it("does not count a repetition that did other steps", async () => {
    const product = fake(needsTag);
    const play = async (sequence: Step[], where: Where): Promise<Attempt> => {
      const attempt = await product.play(sequence, where);
      const skips = product.played.filter((one) => one.where === "new").length > 1;
      return attempt.end === "found" && skips ? { ...attempt, taken: [describeStep] } : attempt;
    };
    const reduction = await reduce(from([tag, describeStep], lost), { ...product, play });
    expect(reduction).toMatchObject({ end: "reduced", shown: 1 });
  });

  it("confirms the result in new installations", async () => {
    const product = fake(needsTag);
    await reduce(from(long, lost), product);
    const confirmed = product.played.filter(({ where }) => where === "new");
    expect(confirmed.map(({ sequence }) => sequence)).toEqual(
      Array.from({ length: TIMES }, () => [tag, describeStep]),
    );
    expect(product.played.slice(-TIMES)).toEqual(confirmed);
  });

  it("still confirms the best journey when the time runs out", async () => {
    const product = fake(needsTag, { budget: 3 * long.length + 24 });
    const reduction = await reduce(from(long, lost), product);
    expect(reduction).toMatchObject({ end: "reduced", finished: false, shown: TIMES });
    expect(reduction).toHaveProperty("minimal.sequence", expect.not.arrayContaining([look]));
    expect(product.msLeft()).toBeGreaterThanOrEqual(0);
  });

  it("does not begin what it could not confirm in time", async () => {
    const product = fake(needsTag, { budget: 3 * long.length + 1 });
    const reduction = await reduce(from(long, lost), product);
    expect(reduction).toMatchObject({ end: "reduced", finished: false, shown: TIMES });
    expect(product.played).toHaveLength(2 * TIMES);
  });

  it("gives no verdict when there is no time to repeat the original", async () => {
    const reduction = await reduce(from(long, lost), fake(needsTag, { budget: 2 * long.length }));
    expect(reduction).toMatchObject({ end: "no verdict" });
  });

  it("tries again once when an attempt says nothing about the product", async () => {
    const product = fake((sequence, where, attempt) =>
      attempt === 2 ? "no answer" : needsTag(sequence, where, attempt),
    );
    expect(await reduce(from(long, lost), product)).toMatchObject({
      end: "reduced",
      inconclusive: ["unreachable"],
    });
  });

  it("gives no verdict when the original cannot be judged", async () => {
    const reduction = await reduce(
      from(long, lost),
      fake(() => "no answer"),
    );
    expect(reduction).toMatchObject({ end: "no verdict", reason: "unreachable" });
  });

  it("does not call a journey the shortest when a shorter one could not be judged", async () => {
    const product = fake((sequence) => (sequence.length < 2 ? "no answer" : [lost]));
    const reduction = await reduce(from([look, tag, describeStep], lost), product);
    expect(reduction).toMatchObject({ minimal: { sequence: { length: 2 } }, finished: false });
  });

  it("never does the same journey twice while it searches", async () => {
    const product = fake(needsTag);
    await reduce(from(long, lost), product);
    const searched = product.played
      .filter(({ where }) => where === "reset")
      .slice(TIMES)
      .map(({ sequence }) => JSON.stringify(sequence));
    expect(new Set(searched).size).toBe(searched.length);
  });
});

describe("reduce with the steps that are really possible", () => {
  const added: Step = {
    act: "upload",
    model: "hinge 1",
    collection: null,
    files: [artifact("hinge 1.gcode")],
  };
  const opening = (model: string): Step => ({ act: "open-model", model });
  const impossible = (step: Step): Finding => ({
    kind: "step-impossible",
    subject: `${step.act} at /`,
    expected: "the step can be done",
    found: `locator.hover: Timeout 15000ms exceeded. Call log: - waiting for getByRole('article')`,
  });

  const library = (isBroken: (model: string, world: World) => boolean) => {
    const taken: Step[] = [];
    const play = async (sequence: Step[]): Promise<Attempt> => {
      const steps: Step[] = [];
      const model = { ...details("anvil"), id: 1, files: [artifact("anvil.gcode")] };
      const nothing = { trash: [], purged: [], trashedCollections: [], orders: [] };
      let world: World = { ...nothing, models: [model], collections: ["tools"] };
      let place: Place = { page: "library", collection: null, filtered: false };
      let found: Finding | null = null;
      const situation = () => ({
        back: false,
        forward: false,
        serial: 9,
        lost: null,
        tabs: 1,
      });
      const journey = {
        offers: () => offersFor({ ...situation(), world, whole: world, place }),
        take: async (step: Step) => {
          steps.push(step);
          taken.push(step);
          if (step.act === "open-trash") place = { page: "trash" };
          if (step.act === "open-library")
            place = { page: "library", collection: null, filtered: false };
          if (step.act === "open-model") {
            const there = world.models.some(({ name }) => name === step.model);
            if (!there || isBroken(step.model, world)) {
              found = impossible(step);
              throw new Error("stop");
            }
            place = { page: "model", model: step.model };
          }
          [world] = results(world, intentOf(step));
        },
      };
      await walk(journey, sequence).catch(() => undefined);
      if (!found) return { end: "agrees", taken: steps };
      return { end: "found", taken: steps, discrepancies: [found], besides: [], said: [] };
    };
    return { taken, play, msLeft: () => 1_000 };
  };

  it("keeps the upload of the Model that cannot be opened", async () => {
    const broken = library((model) => model === "hinge 1");
    const sequence: Step[] = [
      added,
      { act: "open-trash" },
      { act: "open-library" },
      opening("hinge 1"),
    ];
    const reduction = await reduce(from(sequence, impossible(opening("hinge 1"))), broken);
    expect(reduction).toMatchObject({
      end: "reduced",
      minimal: { sequence: [added, opening("hinge 1")] },
      shown: TIMES,
      others: [],
    });
  });

  it("confirms nothing from a step that was never possible", async () => {
    const healthy = library(() => false);
    const sequence = [opening("hinge 1")];
    const reduction = await reduce(from(sequence, impossible(opening("hinge 1"))), healthy);
    expect(reduction).toMatchObject({
      end: "no verdict",
      reason: "only 0 of the 1 steps are possible",
    });
    expect(healthy.taken).toEqual([]);
  });
});
