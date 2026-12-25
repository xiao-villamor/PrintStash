/**
 * The explorer decides which steps a generator may choose and what a run may claim. A step
 * its user could not do is a false alarm, and an empty run must not read as proof.
 */
import { describe, expect, it } from "vitest";
import type { Focus, Place, Situation, Step } from "../e2e-real/explorer/domains";
import { artifact, contentOf } from "../e2e-real/explorer/files";
import { printing as PRINTING } from "../e2e-real/explorer/printing/domain";
import type { Host } from "../e2e-real/explorer/generator";
import { barringOf, overtakingOf, STARTS } from "../e2e-real/explorer/colleague";
import { createGuide } from "../e2e-real/explorer/guide";
import { newTally, type Finding } from "../e2e-real/explorer/journey";
import { covering, knownFindings, type Known } from "../e2e-real/explorer/known";
import {
  doneBy,
  intentOf,
  offersFor,
  outcomeOf,
  pick,
  sharesTarget,
  stateOf,
  TRIALS,
  trialOf,
  weightOf,
  WEIGHTS,
  type Offer,
} from "../e2e-real/explorer/offers";
import { EXIT, summarize, type Run } from "../e2e-real/explorer/report";
import { generator } from "../e2e-real/explorer/seeded";
import { fitted } from "../e2e-real/explorer/shorter";
import type { Discrepancy } from "../e2e-real/observer/judge";
import { worldFor } from "../e2e-real/observer/people";
import type { MultipartSet } from "../e2e-real/observer/sets";
import type { Machine, Print, Workshop } from "../e2e-real/observer/workshop";
import {
  advance,
  results,
  type Artifact,
  type Candidate,
  type Doc,
  type Grant,
  type Mark,
  type Model,
  type Person,
  type Role,
  type World,
} from "../e2e-real/observer/world";

const model = (name: string, collection: string | null = null): Model => ({
  id: 1,
  name,
  description: "",
  tags: [],
  collection,
  favorite: false,
  files: [artifact(`${name}.gcode`)],
});
const marked = (name: string, recommended: boolean): Mark => ({
  sha256: artifact(name).sha256,
  label: "",
  status: "",
  notes: "",
  tags: [],
  recommended,
});
const written = (name: string): Doc => ({ id: 5, name, holds: "text", content: `About ${name}` });
const anvil: Model = {
  ...model("anvil"),
  tags: ["spare"],
  cover: "picture",
  files: ["anvil.gcode", "slice.gcode", "anvil.stl"].map(artifact),
  kept: {
    source: "",
    marks: [marked("anvil.gcode", true), marked("slice.gcode", false), marked("anvil.stl", false)],
    trashedFiles: [artifact("old.stl")],
  },
  papers: { kept: [written("manual")], trashed: [written("old manual")] },
};
const kit = (name: string, details: Partial<MultipartSet> = {}): MultipartSet => ({
  id: 6,
  name,
  description: "",
  tags: [],
  collection: "tools",
  favorite: false,
  cover: null,
  parts: ["base", "arm"].map((part) => ({ name: part, quantity: 1, choices: [90] })),
  ...details,
});
const world: World = {
  models: [anvil, model("bolt"), model("clamp", "tools")],
  trash: ["wedge", "hook"].map((name) => ({ id: 3, name, contents: model(name) })),
  purged: [],
  collections: ["attic", "tools", "tools/small"],
  trashedCollections: [{ collection: "old", paths: ["old"] }],
  orders: [],
  about: ["tools", "tools/small"].map((collection) => ({
    collection,
    description: "",
    tags: ["petg"],
    cover: "picture",
  })),
  views: ["view 1"],
  people: [
    {
      name: "robin",
      grants: [{ collection: "tools", role: "admin", deep: true }],
      views: ["mine"],
    },
    { name: "kim", grants: [], views: [] },
  ],
  person: null,
  documents: [
    { ...written("guide"), collection: "tools" },
    { ...written("draft"), collection: null },
  ],
  trashedDocuments: [{ ...written("old guide"), collection: "tools" }],
  sets: [kit("lamp", { cover: "picture" }), kit("shelf", { collection: null, parts: [] })],
  trashedSets: [kit("old lamp")],
};
const root: Place = { page: "library", collection: null, filtered: false };
const at = (place: Place, changes: Partial<Situation> = {}): Situation => ({
  world,
  whole: changes.world ?? world,
  place,
  tabs: 1,
  back: false,
  forward: false,
  serial: 7,
  lost: null,
  ...changes,
});
const wedge = artifact("wedge.gcode");
const bolt = artifact("bolt.gcode");
const printer = (name: string, changes: Partial<Machine> = {}): Machine => ({
  name,
  does: "ready",
  asks: false,
  drained: false,
  line: "up",
  behind: null,
  received: [{ command: "upload", sha256: bolt.sha256 }],
  ...changes,
});
const print = (file: Artifact, on: string, changes: Partial<Print> = {}): Print => ({
  id: 1,
  file,
  fileId: null,
  model: null,
  printer: on,
  state: "queued",
  known: null,
  priority: "normal",
  gate: "none",
  outside: false,
  due: null,
  anywhere: false,
  canRetry: false,
  counted: true,
  said: false,
  began: false,
  ...changes,
});
const workshop: Workshop = {
  machines: [
    printer("Voron", { does: "printing" }),
    printer("Prusa", { does: "paused" }),
    printer("Ender", { does: "error", drained: true }),
    printer("Mini", { line: "down" }),
    printer("Delta", { line: "slow" }),
    printer("Core"),
    printer("Kobra"),
    printer("Creality", { does: "printing" }),
  ],
  prints: [
    print(wedge, "Voron", { state: "printing" }),
    print(bolt, "Voron"),
    print(wedge, "Voron"),
    print(wedge, "Prusa", { state: "paused" }),
    print(wedge, "Ender", { state: "failed", canRetry: true }),
    print(wedge, "Delta", { state: "completed", gate: "pending" }),
    print(bolt, "Core"),
    print(wedge, "Creality", { state: "unknown" }),
  ],
};
const worldWithPrinters: World = { ...world, workshop };
const PRINTING_PLACES: { name: string; place: Place }[] = [
  { name: "the printers", place: { page: "printers" } },
  { name: "the queue", place: { page: "queue" } },
  { name: "the Model of a print", place: { page: "model", model: "bolt" } },
  ...["Voron", "Prusa", "Core", "Kobra"].flatMap((name) =>
    (["status", "files", "jobs"] as const).map((tab) => ({
      name: `the ${tab} of ${name}`,
      place: { page: "printer" as const, printer: name, tab },
    })),
  ),
];
const PLACES: { name: string; place: Place }[] = [
  { name: "the Library", place: root },
  { name: "a collection", place: { page: "library", collection: "tools", filtered: false } },
  { name: "a filtered Library", place: { page: "library", collection: null, filtered: true } },
  { name: "a Model", place: { page: "model", model: "anvil" } },
  { name: "Trash", place: { page: "trash" } },
  { name: "the documents", place: { page: "documents", collection: "tools" } },
  { name: "a document", place: { page: "document", document: "guide" } },
  { name: "a multipart set", place: { page: "set", set: "lamp" } },
  { name: "the rights of people", place: { page: "access" } },
  { name: "another page", place: { page: "elsewhere" } },
];
function asPerson(place: Place, changes: Partial<Person> = {}, stored = world): Situation {
  const [robin, ...others] = stored.people ?? [];
  const whole = { ...stored, person: "robin", people: [{ ...robin, ...changes }, ...others] };
  return at(place, { whole, world: worldFor(whole) });
}
const inTools: World = {
  ...world,
  models: world.models.map((one) => ({ ...one, collection: "tools" })),
  trash: world.trash.map((one) => ({ ...one, contents: model(one.name, "tools") })),
  documents: world.documents?.map((one) => ({ ...one, collection: "tools" })),
};
const withoutSets: World = { ...inTools, sets: [], trashedSets: [] };
const TOOLS: Place = { page: "library", collection: "tools", filtered: false };
const stepsAt = (situation: Situation) => offersFor(situation).map(({ step }) => step);
const actsAt = (situation: Situation) => new Set(stepsAt(situation).map(({ act }) => act));

const printingAt = (place: Place) => stepsAt(at(place, { world: worldWithPrinters }));

describe("offers", () => {
  it.each<{ page: string; changes: Partial<Situation>; acts: string[] }>([
    { page: "knows them", changes: {}, acts: ["save-view", "rename-view", "delete-view"] },
    { page: "is one of two tabs", changes: { tabs: 2 }, acts: ["save-view"] },
  ])("are $acts of saved views when the page $page", ({ changes, acts }) => {
    const offered = [...actsAt(at(root, changes))].filter((act) => act.endsWith("-view"));
    expect(offered).toEqual(acts);
  });
  it.each(PRINTING_PLACES)("are possible with printers at $name", ({ place }) => {
    const steps = printingAt(place);
    expect(steps.length).toBeGreaterThan(3);
    for (const step of steps)
      expect(() => results(worldWithPrinters, intentOf(step))).not.toThrow();
  });
  it("leave out printers where there are none", () => {
    const acts = actsAt(at({ page: "model", model: "bolt" }));
    expect([...acts].filter((act) => act in PRINTING.acts)).toEqual([]);
  });
  it("leave the printers to themselves while somebody else is at the browser", () => {
    const places = [...PLACES, ...PRINTING_PLACES].map(({ place }) => place);
    const steps = places.flatMap((place) => stepsAt(asPerson(place, {}, worldWithPrinters)));
    const own = new Set(steps.map(({ act }) => act).filter((act) => act in PRINTING.acts));
    const theirs = steps.flatMap((step) => (step.act === "colleague" ? [step.step.act] : []));
    expect([...own].filter((act) => !/^(?:printer-|await-printer$)/.test(act))).toEqual([]);
    expect(own).toContain("printer-finishes");
    expect(theirs).toContain("queue-print");
  });
  it("give no trouble to what happens at a printer", () => {
    const apart = printingAt({ page: "printers" }).filter(({ act }) => act.startsWith("printer-"));
    expect(apart.length).toBeGreaterThan(5);
    expect(apart.filter(({ trouble }) => trouble)).toEqual([]);
  });
  it.each<{ act: Step["act"]; place: Place; printers: string[] }>([
    {
      act: "pause-print",
      place: { page: "printer", printer: "Voron", tab: "status" },
      printers: ["Voron"],
    },
    {
      act: "resume-print",
      place: { page: "printer", printer: "Prusa", tab: "status" },
      printers: ["Prusa"],
    },
    {
      act: "cancel-print",
      place: { page: "printer", printer: "Core", tab: "status" },
      printers: [],
    },
    { act: "confirm-print", place: { page: "queue" }, printers: ["Creality"] },
    { act: "retry-print", place: { page: "queue" }, printers: ["Ender"] },
    { act: "release-printer", place: { page: "queue" }, printers: ["Delta"] },
    { act: "remove-print", place: { page: "queue" }, printers: ["Voron"] },
    { act: "undrain-printer", place: { page: "printers" }, printers: ["Ender"] },
    { act: "printer-returns", place: { page: "printers" }, printers: ["Mini", "Delta"] },
    { act: "printer-is-cleared", place: { page: "printers" }, printers: ["Ender"] },
    {
      act: "start-file",
      place: { page: "printer", printer: "Kobra", tab: "files" },
      printers: ["Kobra"],
    },
    { act: "start-file", place: { page: "printer", printer: "Mini", tab: "files" }, printers: [] },
    { act: "resolve-print", place: { page: "queue" }, printers: ["Voron", "Prusa"] },
    { act: "await-printer", place: { page: "printers" }, printers: ["Core"] },
  ])("let $act only be done to $printers", ({ act, place, printers }) => {
    const named = printingAt(place).flatMap((step) =>
      step.act === act && "printer" in step ? [step.printer] : [],
    );
    expect(new Set(named)).toEqual(new Set(printers));
  });
  it.each(PLACES)("are all possible in the observer's model at $name", ({ place }) => {
    const steps = stepsAt(at(place, { back: true, forward: true }));
    expect(steps.length).toBeGreaterThan(3);
    for (const step of steps) expect(() => results(world, intentOf(step))).not.toThrow();
  });
  it("cover every act somewhere", () => {
    const lost: Step = { act: "describe", model: "anvil", text: "x", trouble: "answer-lost" };
    const acts = PLACES.flatMap(({ place }) => [
      ...actsAt(at(place, { back: true, forward: true, lost })),
      ...actsAt(at(place, { tabs: 2 })),
      ...stepsAt(at(place)).map((step) => doneBy(step).act),
    ]).concat(PRINTING_PLACES.flatMap(({ place }) => printingAt(place).map(({ act }) => act)));
    expect(new Set(acts)).toEqual(new Set(Object.keys(WEIGHTS)));
  });
  it.each<{ act: Step["act"]; place: Place }>([
    { act: "rename", place: root },
    { act: "restore", place: root },
    { act: "upload", place: { page: "model", model: "anvil" } },
    { act: "open-model", place: { page: "library", collection: null, filtered: true } },
    { act: "back", place: root },
    { act: "switch-tab", place: root },
    { act: "repeat", place: root },
  ])("leave out $act where its user could not do it", ({ act, place }) => {
    expect(actsAt(at(place))).not.toContain(act);
  });
  it.each<{ role: Role; allowed: string[] }>([
    { role: "view", allowed: ["favorite"] },
    { role: "edit", allowed: ["favorite", "tag", "upload"] },
    { role: "admin", allowed: ["favorite", "tag", "upload", "create-collection"] },
  ])("are what somebody with the role $role may do", ({ role, allowed }) => {
    const grants = [{ collection: "tools", role, deep: true }];
    const inLibrary = asPerson(TOOLS, { grants });
    const onModel = asPerson({ page: "model", model: "clamp" }, { grants });
    const offered = new Set<string>([...actsAt(inLibrary), ...actsAt(onModel)]);
    const all = ["favorite", "tag", "upload", "create-collection", "delete-tag", "open-trash"];
    expect(all.filter((act) => offered.has(act)).toSorted()).toEqual(allowed.toSorted());
  });
  it("leave out what somebody at the browser may not see", () => {
    const opens = (person: string, grants: Grant[]) =>
      stepsAt(asPerson(root, { name: person, grants })).filter(
        ({ act }) => act === "open-model" || act === "open-collection",
      );
    const grant: Grant = { collection: "tools", role: "view", deep: false };
    expect(opens("robin", [grant])).toEqual([{ act: "open-collection", collection: "tools" }]);
    expect(opens("robin", [])).toEqual([]);
  });
  it("let a colleague take away the right to a step only from somebody who has it", () => {
    const barred = (situation: Situation) =>
      stepsAt(situation).filter(({ trouble }) => trouble === "barred");
    const onClamp: Place = { page: "model", model: "clamp" };
    expect(barred(at(onClamp))).toEqual([]);
    expect(barred(asPerson(onClamp, { grants: [] }))).toEqual([]);
    const twice = ["tools", "tools"].map((collection) => ({
      collection,
      role: "edit" as const,
      deep: true,
    }));
    expect(barred(asPerson(onClamp, { grants: twice }))).toEqual([]);
    const step: Step = { act: "tag", model: "clamp", tags: [], tag: "petg" };
    expect(barred(asPerson(onClamp)).map(({ act }) => act)).toContain(step.act);
    expect(barringOf(step, asPerson(onClamp).whole)).toEqual({
      act: "grant",
      person: "robin",
      collection: "tools",
      role: "view",
      deep: true,
    });
  });
  it("let people try only what they have no right to", () => {
    const tried = stepsAt(at(root)).flatMap((step) =>
      step.act === "colleague" && step.step.act === "overstep" ? [step.step] : [],
    );
    expect(tried).toContainEqual(expect.objectContaining({ person: "kim", collection: "tools" }));
    expect(tried).toContainEqual(expect.objectContaining({ person: "robin", model: "anvil" }));
    const robins = tried.filter(({ person }) => person === "robin");
    const withClamp = robins.filter((one) => "model" in one && one.model === "clamp");
    expect(new Set(withClamp.map(({ tries }) => tries))).toEqual(new Set(["move"]));
    expect(robins).not.toContainEqual(expect.objectContaining({ collection: "tools" }));
    expect(robins).toContainEqual(expect.objectContaining({ document: "draft" }));
    expect(robins).toContainEqual(expect.objectContaining({ set: "shelf", tries: "rename" }));
    expect(robins).not.toContainEqual(expect.objectContaining({ document: "guide" }));
    expect(robins).not.toContainEqual(expect.objectContaining({ set: "lamp" }));
  });
  it.each<{ what: string; kept: Partial<World>; isOffered: boolean }>([
    { what: "holds a multipart set", kept: { trashedSets: [] }, isOffered: false },
    { what: "holds one in Trash", kept: { sets: [] }, isOffered: false },
    { what: "holds none", kept: { sets: [], trashedSets: [] }, isOffered: true },
  ])("delete a collection that $what: $isOffered", ({ kept, isOffered }) => {
    const deleted = stepsAt(at(root, { world: { ...world, ...kept } })).filter(
      (step) => !step.trouble && "collection" in step && step.collection === "tools",
    );
    const acts = deleted.map(({ act }) => act);
    expect(acts.includes("delete-collection")).toBe(isOffered);
  });
  it("put into a set only a Model that it does not hold", () => {
    const [lamp] = world.sets ?? [];
    const held = { ...lamp, parts: [{ name: "base", quantity: 1, choices: [1] }] };
    const models = [model("bolt"), { ...model("clamp"), id: 2 }];
    const added = stepsAt(
      at({ page: "set", set: "lamp" }, { world: { ...world, models, sets: [held] } }),
    ).flatMap((step) => (step.act === "add-part" && !step.trouble ? [step.model] : []));
    expect(added).toEqual(["clamp"]);
  });
  it("list only the Models of the open collection", () => {
    const opened = stepsAt(at({ page: "library", collection: "tools", filtered: false }));
    expect(opened).toContainEqual({ act: "open-model", model: "clamp" });
    expect(opened).not.toContainEqual({ act: "open-model", model: "anvil" });
  });
  it("give an act its weight however many steps it has", () => {
    const total = offersFor(at({ page: "trash" }))
      .filter(({ step }) => step.act === "restore")
      .reduce((sum, { weight }) => sum + weight, 0);
    expect(total).toBeCloseTo(weightOf({ act: "restore", model: "wedge" }));
  });
  it("let the user repeat a step only while its answer is lost", () => {
    const lost: Step = { act: "upload", model: "a", collection: null, files: [], trouble: "slow" };
    expect(stepsAt(at(root, { lost }))[0]).toEqual({
      act: "repeat",
      step: { act: "upload", model: "a", collection: null, files: [] },
    });
  });
  it.each([
    { fraction: 0, index: 0 },
    { fraction: 0.49, index: 0 },
    { fraction: 0.51, index: 1 },
    { fraction: 1, index: 1 },
  ])("are picked by weight at $fraction", ({ fraction, index }) => {
    const steps: Step[] = [{ act: "reload" }, { act: "back" }];
    const offers = steps.map((step) => ({ step, weight: 2 }));
    expect(pick(offers, fraction)).toBe(steps[index]);
  });
});

describe("what the user takes back", () => {
  const tools: World = {
    ...world,
    models: [model("clamp", "tools"), model("lid", "tools")],
  };
  const after = (step: Step): World[] => {
    const known: Candidate[] = [{ world: tools, landed: new Set() }];
    return advance(known, { intent: intentOf(step) }, "lost").map((one) => one.world);
  };
  const names = ({ models }: World) => models.map(({ name }) => name).toSorted();

  it.each([
    { left: "both in Trash", there: [] },
    { left: "one in Trash", there: ["lid"] },
    { left: "none in Trash", there: ["clamp", "lid"] },
  ])("may leave $left when a deletion is undone without an answer", ({ there }) => {
    const step: Step = { act: "undo-delete", models: ["clamp", "lid"], from: "tools" };
    expect(after(step).map(names)).toContainEqual(there);
  });
  it.each([
    { left: "on both", tagged: ["clamp", "lid"] },
    { left: "on one", tagged: ["lid"] },
    { left: "on none", tagged: [] },
  ])("may leave a tag $left when it is undone without an answer", ({ tagged }) => {
    const step: Step = { act: "undo-tag", models: ["clamp", "lid"], from: "tools", tag: "draft" };
    const having = after(step).map(({ models }) =>
      models.filter(({ tags }) => tags.includes("draft")).map(({ name }) => name),
    );
    expect(having).toContainEqual(tagged);
  });
});

describe("the guide", () => {
  const weightOf = (offers: Offer[], trial: string) =>
    offers
      .filter(({ step }) => trialOf(step) === trial)
      .reduce((sum, { weight }) => sum + weight, 0);
  const onModel = at({ page: "model", model: "anvil" });
  const tag: Step = { act: "tag", model: "anvil", tags: [], tag: "petg" };

  it("prefers what the run has not tried from this start", () => {
    const guide = createGuide();
    const weigh = (start: "stocked" | "empty") =>
      weightOf(guide.weigh(offersFor(onModel), onModel, start), "tag");
    const before = weigh("stocked");
    guide.took(tag, onModel, onModel, "stocked");
    expect(weigh("stocked")).toBeLessThan(before / 5);
    expect(weigh("empty")).toBeGreaterThan(weigh("stocked") * 5);
  });
  it("values a road only for what the domain can do at its end", () => {
    const situation = at({ page: "queue" }, { world: worldWithPrinters });
    const road = (focus: Focus) =>
      createGuide(focus)
        .weigh(offersFor(situation), situation, "busy")
        .find(({ step }) => step.act === "open-library")?.weight;
    expect(road("printing")).toBeLessThan(road("all") ?? 0);
  });
  it("offers the steps it was given", () => {
    const offers = offersFor(onModel);
    const weighed = createGuide().weigh(offers, onModel, "stocked");
    expect(weighed.map(({ step }) => step)).toEqual(offers.map(({ step }) => step));
    for (const { weight } of weighed) expect(weight).toBeGreaterThan(0);
  });
  it("leads to a page that a step has changed, until the user sees it", () => {
    const guide = createGuide();
    const trash = (now: Situation) =>
      weightOf(guide.weigh(offersFor(now), now, "stocked"), "open-trash");
    const library = at(root);
    const before = trash(library);
    guide.took({ act: "delete", model: "anvil" }, onModel, library, "stocked");
    expect(trash(library)).toBeGreaterThan(before * 1.5);
    guide.took({ act: "open-trash" }, library, at({ page: "trash" }), "stocked");
    expect(trash(library)).toBeLessThanOrEqual(before);
  });
  it("names every trial that can be offered", () => {
    const offered = PLACES.flatMap(({ place }) => [
      ...stepsAt(at(place, { back: true, forward: true })),
      ...stepsAt(at(place, { tabs: 2 })),
      ...[inTools, withoutSets].flatMap((stored) =>
        stepsAt(asPerson(place.page === "library" ? TOOLS : place, {}, stored)),
      ),
    ])
      .concat(PRINTING_PLACES.flatMap(({ place }) => printingAt(place)))
      .map(trialOf);
    expect([...new Set(offered)].filter((trial) => !TRIALS.includes(trial))).toEqual([]);
    expect(
      TRIALS.filter((trial) => !trial.startsWith("repeat") && !offered.includes(trial)),
    ).toEqual([]);
  });
});

describe("steps", () => {
  it.each<{ step: Step; offered: boolean }>([
    { step: { act: "open-model", model: "anvil" }, offered: true },
    { step: { act: "open-model", model: "never uploaded" }, offered: false },
    { step: { act: "open-collection", collection: "never made" }, offered: false },
    { step: { act: "upload", model: "new", collection: null, files: [] }, offered: true },
    {
      step: { act: "colleague", step: { act: "delete", model: "never uploaded" } },
      offered: false,
    },
  ])("are played only while they are possible, $step gives $offered", ({ step, offered }) => {
    expect(fitted(offersFor(at(root)), step)).toEqual(offered ? step : null);
  });
  it.each<{ one: Step; other: Step; shared: boolean }>([
    {
      one: { act: "describe", model: "anvil", text: "" },
      other: { act: "tag", model: "anvil", tags: [], tag: "" },
      shared: true,
    },
    {
      one: { act: "rename", model: "anvil", to: "bolt" },
      other: { act: "delete", model: "bolt" },
      shared: true,
    },
    {
      one: { act: "describe", model: "anvil", text: "" },
      other: { act: "delete", model: "clamp" },
      shared: false,
    },
    {
      one: { act: "move", model: "anvil", from: null, to: "tools" },
      other: { act: "delete-collection", collection: "tools" },
      shared: false,
    },
  ])("know whether they are about the same thing, $shared", ({ one, other, shared }) => {
    expect(sharesTarget(one, other)).toBe(shared);
  });
  it("are overtaken by a change of something else", () => {
    const describeStep: Step = { act: "describe", model: "anvil", text: "x", trouble: "overtaken" };
    expect(overtakingOf(describeStep, world)).toMatchObject({ act: "tag", tag: "urgent" });
    const rename: Step = { act: "rename", model: "anvil", to: "x", trouble: "overtaken" };
    expect(overtakingOf(rename, world)).toMatchObject({ act: "describe", model: "anvil" });
    expect(overtakingOf({ ...rename, trouble: "slow" }, world)).toBeNull();
  });
  it.each<{ step: Step; outcome: string }>([
    { step: { act: "reload" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "double" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "slow" }, outcome: "done" },
    { step: { act: "delete", model: "anvil", trouble: "refused" }, outcome: "refused" },
    { step: { act: "delete", model: "anvil", trouble: "answer-lost" }, outcome: "lost" },
    { step: { act: "delete", model: "anvil", trouble: "barred" }, outcome: "refused" },
    {
      step: {
        act: "colleague",
        step: { act: "overstep", person: "kim", model: "anvil", tries: "delete" },
      },
      outcome: "refused",
    },
    { step: { act: "delete", model: "anvil", trouble: "request-lost" }, outcome: "lost" },
    { step: { act: "create-collection", collection: "tools", taken: true }, outcome: "refused" },
  ])("end as $outcome for $step", ({ step, outcome }) => {
    expect(outcomeOf(step)).toBe(outcome);
  });
  it("have files whose bytes depend only on their name", () => {
    expect(contentOf("a.gcode")).toEqual(contentOf("a.gcode"));
    expect(artifact("a.gcode").sha256).not.toBe(artifact("b.gcode").sha256);
  });
  it("lead to one state whatever the names are", () => {
    const renamed: World = JSON.parse(
      JSON.stringify(world).replaceAll("anvil", "nut").replaceAll("clamp", "vice"),
    );
    expect(stateOf(at(root, { world: renamed }))).toBe(stateOf(at(root)));
    expect(stateOf(at(root, { tabs: 2 }))).not.toBe(stateOf(at(root)));
  });
});

describe("known findings", () => {
  const stale: Known = {
    id: "stale",
    reason: "The tree keeps the old name.",
    kind: "page-disagrees",
    subject: "^tree at ",
    after: [{ act: "rename" }],
  };
  const found: Discrepancy = {
    kind: "page-disagrees",
    subject: "tree at /models/1",
    expected: "bolt, tools",
    found: "anvil, tools",
  };
  const rename: Step = { act: "rename", model: "anvil", to: "bolt" };

  it("cover the discrepancy their step caused", () => {
    expect(covering([stale], found, [rename, { act: "back" }])).toBe(stale);
  });
  it.each<{ but: string; discrepancy: Discrepancy; recent: Step[] }>([
    { but: "another kind", discrepancy: { ...found, kind: "missing" }, recent: [rename] },
    { but: "another subject", discrepancy: { ...found, subject: "name at /" }, recent: [rename] },
    { but: "no such step", discrepancy: found, recent: [{ act: "reload" }] },
    {
      but: "other names",
      discrepancy: { ...found, expected: "cap, tools", found: "tools" },
      recent: [rename],
    },
  ])("do not cover $but", ({ discrepancy, recent }) => {
    expect(covering([stale], discrepancy, recent)).toBeUndefined();
  });
  it("cover a trouble only where it is named", () => {
    const lost: Known = { ...stale, after: [{ act: "rename", trouble: "answer-lost" }] };
    expect(covering([lost], found, [rename])).toBeUndefined();
    expect(covering([lost], found, [{ ...rename, trouble: "answer-lost" }])).toBe(lost);
  });
  it.each([
    { but: "a list that also lost another entry", shown: "anvil" },
    { but: "an empty list", shown: "nothing" },
  ])("do not cover $but", ({ shown }) => {
    expect(covering([stale], { ...found, found: shown }, [rename])).toBeUndefined();
  });
  it("cover a name with a comma in it", () => {
    const step: Step = { act: "rename", model: "anvil", to: "gear, small 7" };
    const shown = { ...found, expected: "gear, small 7, tools" };
    expect(covering([stale], shown, [step])).toBe(stale);
  });
  it("cover a favorite by its value", () => {
    const lost: Known = { ...stale, subject: "^favorite at ", after: [{ act: "favorite" }] };
    const shown = {
      ...found,
      subject: "favorite at /models/1",
      expected: "true",
      found: "false",
    };
    const step: Step = { act: "favorite", model: "anvil", on: true };
    expect(covering([lost], shown, [step])).toBe(lost);
  });
  it("cover what changes without its user by nothing but its page", () => {
    const badge = knownFindings().find(({ after }) => after === null);
    const shown: Discrepancy = {
      kind: "page-disagrees",
      subject: "status of the printer at /printers/2",
      expected: "paused",
      found: "printing",
    };
    expect(badge && covering([badge], shown, [])).toBe(badge);
    const others = [
      { ...shown, found: "printing twice" },
      { ...shown, subject: "current print at /printers/2" },
      { ...shown, subject: "status of the printer at /printers" },
      { ...shown, kind: "reload-disagrees" as const },
    ];
    expect(others.filter((one) => badge && covering([badge], one, []))).toEqual([]);
  });
  it("each say why they are accepted", () => {
    const written = knownFindings();
    expect(new Set(written.map(({ id }) => id)).size).toBe(written.length);
    for (const { reason, after, found } of written) {
      expect(reason.length).toBeGreaterThan(40);
      expect(after?.length ?? found?.length).toBeGreaterThan(0);
    }
  });
});

describe("report", () => {
  const finding: Finding = { kind: "missing", subject: "Model a", expected: "there", found: "no" };
  const run = (changes: Partial<Run> = {}): Run => ({
    discoveries: [],
    inconclusive: [],
    repeated: [],
    unjudged: [],
    unclosed: [],
    journeys: 10,
    ms: 60_000,
    tally: { ...newTally(), actions: 40, judgedPage: 38, judgedNoPage: 2 },
    stopped: false,
    ...changes,
  });

  it("says how little finding nothing means", () => {
    const { verdict, message, checks } = summarize(run());
    expect(EXIT[verdict]).toBe(0);
    expect(message).toBe("nothing found in 40 actions");
    expect(checks).toMatchObject({ judgedPage: 38, judgedNoPage: 2 });
  });
  it.each([
    { why: "no check judged a page", changes: { tally: { ...newTally(), actions: 9 } } },
    { why: "somebody stopped it", changes: { stopped: true } },
  ])("gives no verdict when $why", ({ changes }) => {
    expect(EXIT[summarize(run(changes)).verdict]).toBe(2);
  });
  it("says how many journeys gave no verdict, even if it was one", () => {
    const { verdict, message } = summarize(run({ inconclusive: ["unsettled"] }));
    expect(EXIT[verdict]).toBe(2);
    expect(message).toBe("no verdict after 40 actions: 1 of 10 journeys gave none");
  });
  it("names what it met of the things that are written down", () => {
    const tally = {
      ...newTally(),
      actions: 64,
      judgedPage: 64,
      known: { "refused-tag-stays": 2 },
      cases: { "request-unhandled-1": 1 },
    };
    const { verdict, message } = summarize(run({ tally }));
    expect(EXIT[verdict]).toBe(0);
    expect(message).toBe(
      "nothing found in 64 actions; met the known finding refused-tag-stays 2 times, the open case request-unhandled-1 once",
    );
  });
  it("counts what was tried, apart from what was only looked at", () => {
    const tally = {
      ...newTally(),
      actions: 4,
      acts: { "open-trash": 3, tag: 1 },
      trials: { "empty: open-trash": 3, "empty: tag, slow": 1 },
      judgedPage: 4,
    };
    const summary = summarize(run({ tally }));
    expect(summary.looks).toBe("75 % of the actions");
    expect(summary.trialsUsed).toBe(`2 of ${TRIALS.length * STARTS.length}`);
  });
  it("reports the shortest discovery with the time to the first", () => {
    const long: Step[] = [{ act: "reload" }, { act: "back" }];
    const discoveries = [
      {
        sequence: long,
        startState: "stocked" as const,
        discrepancies: [finding],
        besides: [],
        said: [],
        ms: 900,
      },
      {
        sequence: long.slice(1),
        startState: "stocked" as const,
        discrepancies: [finding],
        besides: [],
        said: [],
        ms: 5_000,
      },
    ];
    const summary = summarize(run({ discoveries, inconclusive: ["a", "b", "c"] }));
    expect(EXIT[summary.verdict]).toBe(1);
    expect(summary).toMatchObject({
      sequence: [{ act: "back" }],
      startState: "stocked",
      msToDiscrepancy: 900,
      firstLength: 2,
      expected: ["Model a: there"],
      observed: ["missing: no"],
    });
  });
});

describe("seeded generator", () => {
  const play = async (seed: number) => {
    const taken: Step[][] = [];
    const host: Host = {
      seed,
      length: 6,
      tools: "",
      weights: WEIGHTS,
      pick,
      msLeft: () => 1,
      open: () => taken.length < 3,
      journey: async (perform) => {
        const steps: Step[] = [];
        await perform({
          offers: () => offersFor(at(root, { serial: steps.length + 1 })),
          take: async (step) => void steps.push(step),
        });
        taken.push(steps);
      },
    };
    await generator.explore(host);
    return taken;
  };
  it("chooses the same journeys for the same seed", async () => {
    const journeys = await play(158);
    expect(journeys.map((steps) => steps.length)).toEqual([6, 6, 6]);
    expect(await play(158)).toEqual(journeys);
    expect(await play(159)).not.toEqual(journeys);
  });
});
