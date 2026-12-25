/**
 * The observer judges the product for explorers, so a wrong view must be named and a right
 * one must raise nothing. Each kind of discrepancy is fed through the public interface.
 */
import { afterEach, describe, expect, it } from "vitest";
import type { Unended } from "../e2e-real/observer/browser";
import { ErrorAnswered, ReadFailed, Unreachable } from "../e2e-real/observer/session";
import {
  adopt,
  compareStored,
  KINDS,
  type Fact,
  type Kind,
  type Problem,
  type Shown,
  type Stored,
  type StoredDocument,
  type StoredModel,
  type StoredPerson,
} from "../e2e-real/observer/judge";
import { createObserver, Unread, type Observer, type Views } from "../e2e-real/observer/observer";
import type { Line } from "../e2e-real/observer/workshop";
import type { StoredWorkshop } from "../e2e-real/observer/workshop-judge";
import {
  apply,
  type Artifact,
  type Details,
  type Grant,
  type Intent,
  type Kept,
  type Mark,
  type Outcome,
  type World as Known,
} from "../e2e-real/observer/world";

const LIMITS = { patienceMs: 60, timeoutMs: 400 };
const UPLOAD = "POST /server/files/upload";
const START = "POST /printer/print/start?filename=";

const plain: Details = {
  name: "Gear",
  description: "",
  tags: [],
  collection: null,
  favorite: false,
};
const file = (sha256: string, name = `${sha256}.gcode`) => ({ name, sha256 });
const gear = (changes: Partial<StoredModel> = {}): StoredModel => ({
  ...plain,
  id: 1,
  files: [file("gear")],
  gcodes: 1,
  fileIds: [10],
  ...changes,
});
const cards = (...values: string[]): Fact => ({ name: "cards", values, complete: true });

type Reload = { [View in "facts" | "absent"]: Shown[View] | null };
type Failure = { read: Error | null; lost: boolean };
type Waits = { page: string | null; unended: Unended | null };

function installation() {
  const stored: Stored = {
    models: [gear()],
    trash: [],
    collections: [{ id: 1, path: "Parts", address: "parts" }],
    trashedCollections: [],
  };
  const problems: Problem[] = [];
  const notices: string[] = [];
  const open: string[] = [];
  const unmade: string[] = [];
  const failed: { id: string; kind: string; error: string }[] = [];
  const printer = {
    commands: ["seen"].slice(1),
    files: [{ path: "old.gcode", sha256: "old", fresh: false }],
  };
  const page: Shown = {
    address: "/",
    facts: [cards("Gear")],
    absent: [],
    alerts: [],
    deep: false,
  };
  const reload: Reload = { facts: null, absent: null };
  const failure: Failure = { read: null, lost: false };
  const waits: Waits = { page: null, unended: null };
  const views: Views = {
    stored: async () => {
      if (failure.read) throw failure.read;
      return structuredClone(stored);
    },
    printed: async () => ({
      commands: [...printer.commands],
      files: structuredClone(printer.files),
    }),
    shown: async () => structuredClone(page),
    reloaded: async () =>
      structuredClone({
        ...page,
        facts: reload.facts ?? page.facts,
        absent: reload.absent ?? page.absent,
      }),
    evidence: () => ({ problems: [...problems], notices: [...notices] }),
    said: () => [...notices],
    work: async () => ({ open: [...open], failed: [...failed] }),
    derived: async () => [...unmade],
    waiting: () => waits.page,
    activity: () => 0,
    unended: () => waits.unended,
    endCheck: async (judged) => {
      if (!judged) return;
      printer.commands.splice(0, judged.printed.commands.length);
      for (const held of printer.files) held.fresh = false;
      problems.splice(0, judged.problems.length);
    },
    lost: () => failure.lost,
  };
  const show = (...facts: Fact[]) => page.facts.splice(0, Infinity, ...facts);
  return {
    stored,
    problems,
    notices,
    open,
    unmade,
    failed,
    printer,
    page,
    reload,
    failure,
    waits,
    views,
    show,
  };
}

type World = ReturnType<typeof installation>;
type Scene = {
  act?: (observer: Observer) => void;
  right: (world: World) => void;
  wrong: (world: World) => void;
};

const add: Intent = {
  do: "add-model",
  details: { ...plain, name: "Bracket" },
  files: [file("bracket")],
};
const bracket = (id = 2) => gear({ id, name: "Bracket", files: [file("bracket")] });
const describeGear: Intent = {
  do: "edit",
  models: ["Gear"],
  set: { description: "Two", tags: ["x"] },
};
const order = (start: boolean): Intent => ({ do: "print", order: { sha256: "gear", start } });
const nothing = () => undefined;
const failedRead: Extract<Problem, { kind: "request" }> = {
  kind: "request",
  method: "GET",
  address: "/api/v1/models",
  reason: "status 500",
  code: null,
  lookup: null,
  notices: 0,
  recovered: false,
  reread: false,
};
const deadRead: typeof failedRead = {
  ...failedRead,
  address: "/api/v1/models/1/print-jobs",
  reason: "status 404",
};
const withoutGear = ({ stored, show }: World) => {
  stored.models = [];
  stored.trash = [{ id: 1, name: "Gear" }];
  show(cards());
};
const received = (world: World, sha256: string, ...commands: string[]) => {
  world.printer.files.push({ path: `${sha256}.gcode`, sha256, fresh: true });
  world.printer.commands.push(...commands);
};

const looks: Grant = { collection: "Parts", role: "view", deep: true };
const kim: StoredPerson = {
  name: "kim",
  grants: [],
  models: [],
  favorites: [],
  trash: [],
  collections: [],
  trashedCollections: [],
  documents: [],
  documentTrash: [],
  sets: [],
  setTrash: [],
  closedSets: [],
  views: [],
  reached: [],
};

const SCENES = {
  missing: {
    right: nothing,
    wrong: ({ stored, show }) => {
      stored.models = [];
      show(cards());
    },
  },
  returned: {
    act: (observer) => observer.record({ do: "delete", models: ["Gear"] }, "done"),
    right: ({ stored, show }) => {
      stored.models = [];
      stored.trash = [{ id: 1, name: "Gear" }];
      show(cards());
    },
    wrong: nothing,
  },
  duplicated: {
    act: (observer) => observer.record(add, "done"),
    right: ({ stored, show }) => {
      stored.models.push(bracket());
      show(cards("Gear", "Bracket"));
    },
    wrong: ({ stored, show }) => {
      stored.models.push(bracket(), bracket(3));
      show(cards("Gear", "Bracket", "Bracket"));
    },
  },
  unexpected: {
    right: nothing,
    wrong: ({ stored, show }) => {
      stored.models.push(bracket());
      show(cards("Gear", "Bracket"));
    },
  },
  replaced: {
    right: nothing,
    wrong: ({ stored }) => {
      stored.models = [gear({ id: 9 })];
    },
  },
  "bytes-changed": {
    right: nothing,
    wrong: ({ stored }) => {
      stored.models = [gear({ files: [file("other", "gear.gcode")] })];
    },
  },
  "field-changed": {
    act: (observer) => observer.record(describeGear, "done"),
    right: ({ stored }) => {
      stored.models = [gear({ description: "Two", tags: ["x"] })];
    },
    wrong: ({ stored }) => {
      stored.models = [gear({ description: "Two" })];
    },
  },
  "half-applied": {
    act: (observer) => observer.record(describeGear, "lost"),
    right: ({ stored }) => {
      stored.models = [gear({ description: "Two", tags: ["x"] })];
    },
    wrong: ({ stored }) => {
      stored.models = [gear({ description: "Two" })];
    },
  },
  "refused-but-changed": {
    act: (observer) => observer.record(describeGear, "refused"),
    right: ({ notices }) => notices.push("Could not save"),
    wrong: ({ notices, stored }) => {
      notices.push("Could not save");
      stored.models = [gear({ description: "Two", tags: ["x"] })];
    },
  },
  "refused-in-silence": {
    act: (observer) => observer.record(describeGear, "refused"),
    right: ({ notices }) => notices.push("Could not save"),
    wrong: nothing,
  },
  "work-failed": {
    right: nothing,
    wrong: ({ failed }) => failed.push({ id: "a", kind: "preview", error: "crashed" }),
  },
  "api-error": {
    right: nothing,
    wrong: ({ failure }) => {
      failure.read = new ErrorAnswered("/api/v1/models", 500);
    },
  },
  "page-disagrees": {
    right: ({ show }) =>
      show(cards("Gear"), { name: "folders", values: ["Parts"], complete: true }),
    wrong: ({ show }) => show(cards("Gear"), { name: "folders", values: [], complete: true }),
  },
  "page-incomplete": {
    right: ({ page }) => {
      page.absent = ["total"];
      page.alerts = ["Could not load the Library"];
    },
    wrong: ({ page }) => {
      page.absent = ["total"];
    },
  },
  "reload-disagrees": {
    right: ({ reload }) => {
      reload.facts = [cards("Gear")];
    },
    wrong: ({ reload }) => {
      reload.facts = [];
    },
  },
  "needless-error": {
    act: (observer) => observer.record({ do: "delete", models: ["Gear"] }, "done"),
    right: (world) => {
      withoutGear(world);
      world.problems.push(deadRead);
    },
    wrong: (world) => {
      withoutGear(world);
      world.problems.push(deadRead);
      world.notices.push("Could not load the Model");
    },
  },
  "command-missing": {
    act: (observer) => observer.record(order(true), "done"),
    right: (world) => received(world, "gear", UPLOAD, `${START}gear.gcode`),
    wrong: (world) => received(world, "gear", UPLOAD),
  },
  "command-extra": {
    act: (observer) => observer.record(order(false), "done"),
    right: (world) => received(world, "gear", UPLOAD),
    wrong: (world) => received(world, "gear", UPLOAD, `${START}gear.gcode`),
  },
  "command-wrong-file": {
    act: (observer) => observer.record(order(true), "done"),
    right: (world) => received(world, "gear", UPLOAD, `${START}gear.gcode`),
    wrong: (world) => received(world, "other", UPLOAD, `${START}other.gcode`),
  },
  "page-error": {
    right: nothing,
    wrong: ({ problems }) => problems.push({ kind: "page-error", text: "x is undefined" }),
  },
  "console-error": {
    right: nothing,
    wrong: ({ problems }) => problems.push({ kind: "console-error", text: "bad key" }),
  },
  "request-unhandled": {
    right: ({ problems, notices }) => {
      problems.push(failedRead);
      notices.push("Could not load the Library");
    },
    wrong: ({ problems }) => problems.push(failedRead),
  },
  exposed: {
    right: ({ stored }) => void (stored.people = [kim]),
    wrong: ({ stored }) =>
      void (stored.people = [{ ...kim, models: [{ id: 1, name: "Gear", role: "view" }] }]),
  },
  withheld: {
    right: ({ stored }) => {
      stored.people = [
        { ...kim, grants: [looks], collections: [{ id: 1, name: "Parts", role: "view" }] },
      ];
    },
    wrong: ({ stored }) => void (stored.people = [{ ...kim, grants: [looks] }]),
  },
} satisfies Record<Kind, Scene>;

const kindsOf = (verdict: Awaited<ReturnType<Observer["check"]>>) =>
  verdict.verdict === "disagrees" ? verdict.discrepancies.map(({ kind }) => kind) : [];

describe("observer", () => {
  const timers: NodeJS.Timeout[] = [];
  const later = (change: () => void) => timers.push(setTimeout(change, 100));
  afterEach(() => timers.splice(0).forEach(clearTimeout));

  describe.each(KINDS)("%s", (kind) => {
    const { act = nothing, right, wrong }: Scene = SCENES[kind];
    it("is reported for a wrong view", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      act(observer);
      wrong(world);
      expect(new Set(kindsOf(await observer.check()))).toEqual(new Set([kind]));
    });
    it("is not reported for the right view", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      act(observer);
      right(world);
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
  });

  describe("lost responses", () => {
    it("accepts an action that never took effect", async () => {
      const observer = await createObserver(installation().views, LIMITS);
      observer.record(add, "lost");
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it.each(["before the retry", "only at the end"])(
      "expects one Model after a retry, checked %s",
      async (when) => {
        const world = installation();
        const observer = await createObserver(world.views, LIMITS);
        const action = observer.record(add, "lost");
        world.stored.models.push(bracket());
        world.show(cards("Gear", "Bracket"));
        if (when === "before the retry") await observer.check();
        observer.retry(action, "done");
        expect(await observer.check()).toMatchObject({ verdict: "agrees" });

        world.stored.models.push(bracket(3));
        world.show(cards("Gear", "Bracket", "Bracket"));
        expect(kindsOf(await observer.check())).toEqual(["duplicated"]);
      },
    );
    it("expects the Model of a retry whose first attempt had no effect", async () => {
      const observer = await createObserver(installation().views, LIMITS);
      const action = observer.record(add, "lost");
      await observer.check();
      observer.retry(action, "done");
      expect(kindsOf(await observer.check())).toEqual(["missing"]);
    });
    it("expects one delivery after a retried print", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.retry(observer.record(order(false), "lost"), "done");
      received(world, "gear", UPLOAD, UPLOAD);
      expect(kindsOf(await observer.check())).toEqual(["command-extra"]);
    });
    it("lets the open page show all of the state before", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "lost");
      world.stored.models.push(bracket());
      world.reload.facts = [cards("Gear", "Bracket")];
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("expects a page loaded again to show what is stored", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "lost");
      world.stored.models.push(bracket());
      expect(kindsOf(await observer.check())).toEqual(["page-disagrees"]);
    });
    it("does not expect a second file from a retried upload", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.retry(observer.record(add, "lost"), "done");
      world.stored.models.push({ ...bracket(), files: [file("bracket"), file("bracket")] });
      world.show(cards("Gear", "Bracket"));
      expect(kindsOf(await observer.check())).toEqual(["duplicated"]);
    });
    it("names an unrelated loss as what it is", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "lost");
      world.stored.collections = [];
      expect(kindsOf(await observer.check())).toEqual(["missing"]);
    });
  });

  describe("a change from a page that may be out of date", () => {
    const changed = async (write: (world: World) => void) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(describeGear, "doubtful");
      write(world);
      return kindsOf(await observer.check());
    };
    it("may be saved", async () => {
      const saved = gear({ description: "Two", tags: ["x"] });
      expect(await changed(({ stored }) => (stored.models = [saved]))).toEqual([]);
    });
    it("may be refused if its user is told", async () => {
      expect(await changed(({ notices }) => notices.push("Somebody changed it"))).toEqual([]);
    });
    it("may not be dropped in silence", async () => {
      expect(await changed(nothing)).toEqual(["refused-in-silence"]);
    });
    it("may not be saved by half", async () => {
      const half = gear({ description: "Two" });
      expect(
        await changed(({ stored, notices }) => {
          stored.models = [half];
          notices.push("Somebody changed it");
        }),
      ).toContain("half-applied");
    });
  });

  describe("a change by somebody else", () => {
    const seen = async (outdated: boolean, reloaded: Fact) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "done");
      world.stored.models.push(bracket());
      world.reload.facts = [reloaded];
      return kindsOf(await observer.check({ outdated }));
    };
    it("may be unknown to the open page", async () => {
      expect(await seen(true, cards("Gear", "Bracket"))).toEqual([]);
      expect(await seen(false, cards("Gear", "Bracket"))).toEqual(["page-disagrees"]);
    });
    it("is not looked for on a page that nobody loads again", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.reload.facts = [cards("Other")];
      expect(kindsOf(await observer.check({ reload: false }))).toEqual([]);
      expect(kindsOf(await observer.check())).toContain("reload-disagrees");
    });
    it("must be on a page loaded again", async () => {
      expect(await seen(true, cards("Gear"))).toEqual(["page-disagrees"]);
    });
  });

  describe("work that failed beside a refused or lost action", () => {
    it.each<{ outcome: Outcome; kind: string; kinds: Kind[] }>([
      { outcome: "refused", kind: "storage.inventory", kinds: ["work-failed"] },
      { outcome: "lost", kind: "storage.inventory", kinds: ["work-failed"] },
      { outcome: "lost", kind: "derivatives.preview", kinds: [] },
    ])("$kind gives $kinds after $outcome", async ({ outcome, kind, kinds }) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(describeGear, outcome);
      world.notices.push("Could not save");
      world.failed.push({ id: "a", kind, error: "crashed" });
      expect(kindsOf(await observer.check())).toEqual(kinds);
    });
  });

  describe("prints", () => {
    it("notices other bytes although the printer already held the right file", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(order(false), "done");
      received(world, "gear", UPLOAD);
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
      observer.record(order(false), "done");
      received(world, "other", UPLOAD);
      expect(kindsOf(await observer.check())).toEqual(["command-wrong-file"]);
    });
    it("reports any command nobody gave", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.printer.commands.push("POST /printer/emergency_stop");
      expect(kindsOf(await observer.check())).toEqual(["command-extra"]);
    });
  });

  describe("collections", () => {
    const remove: Intent = { do: "delete-collection", collection: "Parts" };
    const purge: Intent = { do: "purge-collection", collection: "Parts" };
    it.each<{ left: string; after: Intent[]; trash: string[]; live: boolean; kind: Kind }>([
      { left: "vanished", after: [], trash: [], live: false, kind: "missing" },
      { left: "never deleted", after: [remove], trash: [], live: true, kind: "returned" },
      { left: "missing from Trash", after: [remove], trash: [], live: false, kind: "missing" },
      {
        left: "never purged",
        after: [remove, purge],
        trash: ["Parts"],
        live: false,
        kind: "returned",
      },
    ])("reports one that was $left", async ({ after, trash, live, kind }) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      for (const intent of after) observer.record(intent, "done");
      world.stored.trashedCollections = trash;
      if (!live) world.stored.collections = [];
      expect(kindsOf(await observer.check())).toEqual([kind]);
    });
  });

  it("accepts a failed request that succeeded later", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.problems.push({ ...failedRead, recovered: true });
    expect(await observer.check()).toMatchObject({ verdict: "agrees" });
  });

  describe("thumbnails read while access changed", () => {
    const outdated: typeof failedRead = {
      ...failedRead,
      address: "/api/v1/models/browse/thumbnails?model_id=[hidden]",
      reason: "status 409",
      code: "browse_refresh_required",
      reread: true,
    };
    const judged = async (problem: Problem) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.problems.push(problem);
      return kindsOf(await observer.check());
    };
    it("may be refused if the page reads the list again", async () => {
      expect(await judged(outdated)).toEqual([]);
    });
    it.each<{ but: string; problem: Problem }>([
      { but: "a page that did not recover", problem: { ...outdated, reread: false } },
      { but: "another code", problem: { ...outdated, code: "edit_conflict" } },
      { but: "an answer without a code", problem: { ...outdated, code: null } },
      { but: "another status", problem: { ...outdated, reason: "status 500" } },
      { but: "a change", problem: { ...outdated, method: "POST" } },
      { but: "the list itself", problem: { ...outdated, address: "/api/v1/models/browse" } },
      {
        but: "another read below it",
        problem: { ...outdated, address: "/api/v1/models/browse/thumbnails/1" },
      },
    ])("does not excuse $but", async ({ problem }) => {
      expect(await judged(problem)).toEqual(["request-unhandled"]);
    });
    const refusals = (count: number) => Array.from({ length: count }, () => outdated);
    it.each([
      { count: 10, kinds: [] },
      { count: 11, kinds: ["request-unhandled"] },
    ])("may be refused $count times: $kinds", async ({ count, kinds }) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.problems.push(...refusals(count));
      expect(kindsOf(await observer.check())).toEqual(kinds);
    });
    it("are a finding if the page never settles because of them", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.problems.push(...refusals(11));
      world.waits.page = "2 requests of the page";
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
  });

  describe("a printer", () => {
    const received = [
      { command: "upload", sha256: "gear" },
      { command: "start", sha256: "gear" },
    ];
    const printing: StoredWorkshop = {
      machines: [
        {
          id: 1,
          name: "Voron",
          status: "printing",
          drained: false,
          asks: false,
          does: "printing",
          prints: "gear",
          received,
          runs: [],
        },
      ],
      prints: [
        {
          id: 1,
          file: file("gear"),
          fileId: 10,
          printer: "Voron",
          state: "printing",
          gate: "none",
          priority: "normal",
          outside: false,
          canRetry: false,
          seconds: null,
          run: null,
        },
      ],
    };
    const workplace = async () => {
      const world = installation();
      world.stored.workshop = structuredClone(printing);
      world.page.address = "/printers/1";
      world.show();
      return { world, observer: await createObserver(world.views, LIMITS) };
    };
    const read = (address: string, method = "GET"): Problem => ({
      ...failedRead,
      method,
      address,
      reason: "status 502",
    });
    const mesh = "/api/v1/printers/1/bed-mesh";
    const send: Intent = {
      do: "send-print",
      model: "Gear",
      file: file("wedge"),
      printer: "Voron",
      start: true,
    };
    const down = { do: "connect", printer: "Voron", line: "down" } as const;

    it("cannot be asked while it is out of reach, if its page says so", async () => {
      const { world, observer } = await workplace();
      observer.record(down, "done", "colleague");
      world.page.away = true;
      world.problems.push(read(mesh));
      expect(kindsOf(await observer.check())).toEqual([]);
    });
    it.each<{ but: string; wrong: (world: World) => void; problem?: Problem; line?: Line }>([
      { but: "a page that does not say so", wrong: ({ page }) => (page.away = false) },
      { but: "the page of another printer", wrong: ({ page }) => (page.address = "/printers/2") },
      { but: "a printer in reach", wrong: nothing, line: "slow" },
      { but: "a command", wrong: nothing, problem: read(mesh, "POST") },
      { but: "another printer", wrong: nothing, problem: read("/api/v1/printers/2/bed-mesh") },
      { but: "another read", wrong: nothing, problem: read("/api/v1/models/1") },
    ])("does not excuse $but", async ({ wrong, problem = read(mesh), line = "down" }) => {
      const { world, observer } = await workplace();
      const joined: Intent = { do: "connect", printer: "Voron", line };
      observer.record(joined, "done", "colleague");
      world.page.away = true;
      world.problems.push(problem);
      wrong(world);
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it.each<{ how: string; notice: string[]; kinds: Kind[] }>([
      { how: "aloud", notice: ["The printer is busy"], kinds: [] },
      { how: "in silence", notice: [], kinds: ["refused-in-silence"] },
    ])("that is busy may refuse a print $how: $kinds", async ({ notice, kinds }) => {
      const { world, observer } = await workplace();
      observer.record(send, "done");
      world.notices.push(...notice);
      expect(kindsOf(await observer.check())).toEqual(kinds);
    });
    it("that began a print over another one is not blamed for its silence too", async () => {
      const { world, observer } = await workplace();
      observer.record(send, "done");
      world.stored.workshop?.machines[0].received.push({ command: "start", sha256: "wedge" });
      expect(kindsOf(await observer.check())).toEqual(["command-extra"]);
    });
  });

  describe("a sidebar with a filter", () => {
    const shown = async (address: string, name: string, ...values: string[]) => {
      const world = installation();
      world.stored.collections = ["Parts", "Parts/Small", "Spares"].map((path, at) => ({
        id: at + 1,
        path,
        address: path.toLowerCase(),
      }));
      world.stored.models = [
        gear({ collection: "Parts/Small", favorite: true }),
        gear({ id: 2, name: "Loose", favorite: true, files: [file("loose")] }),
        gear({ id: 3, name: "Plain", files: [file("plain")] }),
      ];
      world.page.address = address;
      world.show({ name, values, complete: true });
      const verdict = await (await createObserver(world.views, LIMITS)).check();
      return verdict.verdict === "disagrees"
        ? verdict.discrepancies.map(({ expected, found }) => ({ expected, found }))
        : [];
    };
    it.each([
      { address: "/?favorites=true&v=models", name: "folder tree", values: ["Parts"] },
      { address: "/?favorites=true&v=models", name: "tree", values: ["Parts", "Loose"] },
      { address: "/?type=all&tag=petg", name: "folder tree", values: ["Spares"] },
      { address: "/?type=all&tag=petg", name: "folder tree", values: [] },
      { address: "/?favorites=true&tag=petg", name: "tree", values: [] },
      { address: "/?q=gear", name: "folder tree", values: ["Parts", "Spares"] },
    ])("may show $values in the $name at $address", async ({ address, name, values }) => {
      expect(await shown(address, name, ...values)).toEqual([]);
    });
    it.each([
      {
        but: "a collection that does not exist",
        address: "/?tag=petg",
        name: "folder tree",
        values: ["Ghosts"],
        expected: "Parts, Spares",
      },
      {
        but: "a missing branch with a favorite",
        address: "/?favorites=true&v=models",
        name: "folder tree",
        values: ["Spares"],
        expected: "Parts",
      },
      {
        but: "a branch without a favorite",
        address: "/?favorites=true&v=models",
        name: "folder tree",
        values: ["Parts", "Spares"],
        expected: "Parts",
      },
      {
        but: "a missing favorite outside collections",
        address: "/?favorites=true&v=models",
        name: "tree",
        values: ["Parts"],
        expected: "Loose, Parts",
      },
      {
        but: "a missing collection beside a search text",
        address: "/?q=gear",
        name: "folder tree",
        values: ["Parts"],
        expected: "Parts, Spares",
      },
      {
        but: "a missing collection on the page of a Model",
        address: "/models/1?favorites=true",
        name: "folder tree",
        values: ["Parts"],
        expected: "Parts, Spares",
      },
    ])("does not excuse $but", async ({ address, name, values, expected }) => {
      expect(await shown(address, name, ...values)).toEqual([
        { expected, found: values.join(", ") },
      ]);
    });
  });

  describe("an answer that is an error", () => {
    const failsOnce = (world: World, view: "stored" | "work", error: Error, also = nothing) => {
      const read = world.views[view];
      let left = 1;
      const answer = async () => {
        if (left > 0) {
          left -= 1;
          also();
          throw error;
        }
        return read();
      };
      Object.assign(world.views, { [view]: answer });
    };
    const broken = new ErrorAnswered("/api/v1/models", 500);

    it.each(["stored", "work"] as const)(
      "is reported if only one read of %s has it",
      async (view) => {
        const world = installation();
        const observer = await createObserver(world.views, LIMITS);
        failsOnce(world, view, broken);
        expect(await observer.check()).toMatchObject({
          verdict: "disagrees",
          discrepancies: [{ kind: "api-error", found: "/api/v1/models answered 500" }],
        });
        expect(await observer.check()).toMatchObject({ verdict: "agrees" });
      },
    );
    it("is reported by the first check if it came before the first action", async () => {
      const world = installation();
      failsOnce(world, "stored", broken);
      const observer = await createObserver(world.views, LIMITS);
      expect(kindsOf(await observer.check())).toEqual(["api-error"]);
    });
    it("is reported although the page could not be read at that moment", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      const { shown } = world.views;
      failsOnce(world, "stored", broken);
      world.views.shown = async () => {
        world.views.shown = shown;
        throw new Unread("Execution context was destroyed");
      };
      expect(kindsOf(await observer.check())).toEqual(["api-error"]);
    });
    it("is reported although a service is gone afterwards", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      failsOnce(world, "stored", broken);
      world.failure.read = new Unreachable("models did not answer");
      expect(kindsOf(await observer.check())).toEqual(["api-error"]);
      expect(await observer.check()).toMatchObject({ reason: "unreachable" });
    });
    it("forgets nothing that the check should have judged", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "done");
      failsOnce(world, "stored", broken);
      expect(kindsOf(await observer.check())).toEqual(["api-error"]);
      expect(kindsOf(await observer.check())).toEqual(["missing"]);
    });
    it.each([
      { status: 404, moving: true, kinds: [] },
      { status: 404, moving: false, kinds: ["api-error"] },
      { status: 500, moving: true, kinds: ["api-error"] },
    ])("$status is reported as $kinds, page moving: $moving", async ({ status, moving, kinds }) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      let activity = 0;
      world.views.activity = () => activity;
      failsOnce(world, "stored", new ErrorAnswered("/api/v1/models/1", status), () => {
        if (moving) activity += 1;
      });
      expect(kindsOf(await observer.check())).toEqual(kinds);
    });
    it("is not what an overloaded service gives", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      failsOnce(world, "stored", new Unreachable("/api/v1/models did not answer"));
      expect(await observer.check()).toMatchObject({
        verdict: "inconclusive",
        reason: "unreachable",
      });
    });
    it("is not a list that was read while it changed", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      failsOnce(world, "stored", new ReadFailed("collection 9 is used and not listed"));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
  });

  describe("a look-up of a collection", () => {
    const lookedUp = (lookup: string): typeof failedRead => ({
      ...deadRead,
      address: "/api/v1/collections/lookup?path=[hidden]",
      lookup,
    });
    const LOOKUPS = ["?c=parts", "collections/1"];
    const remove: Intent = { do: "delete-collection", collection: "Parts" };
    const deleted = async (by: "user" | "colleague") => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(remove, "done", by);
      Object.assign(world.stored, { collections: [], trashedCollections: ["Parts"] });
      return { world, observer };
    };
    it.each(LOOKUPS)("may be answered 404 for %s once the user deleted it", async (lookup) => {
      const { world, observer } = await deleted("user");
      world.problems.push(lookedUp(lookup));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
      world.problems.push(lookedUp(lookup));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("may not show an error for it", async () => {
      const { world, observer } = await deleted("user");
      world.problems.push(lookedUp("?c=parts"));
      world.notices.push("Could not load the collection");
      expect(kindsOf(await observer.check())).toEqual(["needless-error"]);
    });
    it.each(LOOKUPS)("does not excuse %s if a colleague deleted it", async (lookup) => {
      const { world, observer } = await deleted("colleague");
      world.problems.push(lookedUp(lookup));
      expect(await observer.check()).toMatchObject({
        discrepancies: [{ expected: "a notice, as somebody else deleted it" }],
      });
    });
    it.each<{ but: string; problem: Problem }>([
      { but: "another collection", problem: lookedUp("?c=part") },
      { but: "another id", problem: lookedUp("collections/11") },
      { but: "another answer", problem: { ...lookedUp("?c=parts"), reason: "status 500" } },
    ])("does not excuse $but", async ({ problem }) => {
      const { world, observer } = await deleted("user");
      world.problems.push(problem);
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it("does not excuse one that still exists", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.problems.push(lookedUp("?c=parts"));
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it("does not excuse the old address of one that was renamed", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "rename-collection", collection: "Parts", to: "Spares" }, "done");
      world.stored.collections = [{ id: 1, path: "Spares", address: "spares" }];
      world.problems.push(lookedUp("?c=parts"));
      expect(await observer.check()).toMatchObject({
        discrepancies: [{ expected: "a notice or a successful retry" }],
      });
    });
  });

  describe("a read of something the user deleted", () => {
    const remove: Intent = { do: "delete", models: ["Gear"] };
    const removed = async (outcome: Outcome = "done") => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(remove, outcome);
      withoutGear(world);
      return { world, observer };
    };
    it.each(["/api/v1/models/1", "/api/v1/models/1/print-jobs?limit=5", "/api/v1/files/10/raw"])(
      "may be answered 404 at %s",
      async (address) => {
        const { world, observer } = await removed();
        world.problems.push({ ...deadRead, address });
        expect(await observer.check()).toMatchObject({ verdict: "agrees" });
        world.problems.push({ ...deadRead, address });
        expect(await observer.check()).toMatchObject({ verdict: "agrees" });
      },
    );
    it("may be answered 404 for a collection with its Models", async () => {
      const world = installation();
      world.stored.models = [gear({ collection: "Parts" })];
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "delete-collection", collection: "Parts" }, "done");
      withoutGear(world);
      world.stored.collections = [];
      world.stored.trashedCollections = ["Parts"];
      world.problems.push(deadRead, { ...deadRead, address: "/api/v1/collections/1" });
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it.each<{ but: string; problem: Problem }>([
      { but: "another answer", problem: { ...deadRead, reason: "status 500" } },
      { but: "a change", problem: { ...deadRead, method: "PATCH" } },
      { but: "another Model", problem: { ...deadRead, address: "/api/v1/models/11" } },
      { but: "a list", problem: { ...deadRead, address: "/api/v1/models" } },
    ])("does not excuse $but", async ({ problem }) => {
      const { world, observer } = await removed();
      world.problems.push(problem);
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it("does not excuse a Model that is still stored", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.problems.push(deadRead);
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it("does not excuse a Model that came back", async () => {
      const { world, observer } = await removed();
      await observer.check();
      observer.record({ do: "restore", models: ["Gear"] }, "done");
      Object.assign(world.stored, { models: [gear()], trash: [] });
      world.show(cards("Gear"));
      world.problems.push(deadRead);
      expect(kindsOf(await observer.check())).toEqual(["request-unhandled"]);
    });
    it("may come with the notice of a refused action", async () => {
      const { world, observer } = await removed();
      await observer.check();
      const collection = "Parts";
      observer.record({ do: "create-collection", collection }, "refused");
      world.problems.push({ ...deadRead, notices: world.notices.length });
      world.notices.push("That name is taken");
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
  });

  describe("a page of a deleted Model", () => {
    const stay = async (outcome: Outcome) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "delete", models: ["Gear"] }, outcome);
      withoutGear(world);
      Object.assign(world.page, { address: "/models/1", facts: [], alerts: ["Model not found"] });
      world.problems.push(deadRead);
      return observer;
    };
    it("must not stay open once the user deleted it", async () => {
      const verdict = await (await stay("done")).check();
      expect(verdict).toMatchObject({
        discrepancies: [{ kind: "page-disagrees", subject: "page at /models/1" }],
      });
    });
    it("must not stay open for a collection either", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "delete-collection", collection: "Parts" }, "done");
      Object.assign(world.stored, { collections: [], trashedCollections: ["Parts"] });
      const alerts = ["This collection may have been deleted"];
      Object.assign(world.page, { address: "/?type=all&c=parts&cid=1", facts: [], alerts });
      const verdict = await observer.check();
      expect(verdict).toMatchObject({
        discrepancies: [
          {
            kind: "page-disagrees",
            expected: "another page, as Parts is deleted",
            found: alerts[0],
          },
        ],
      });
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("may stay open while the user does not know whether it worked", async () => {
      expect(await (await stay("lost")).check()).toMatchObject({ verdict: "agrees" });
    });
    it("may be opened again by going back", async () => {
      const observer = await stay("done");
      observer.record({ do: "look" }, "done");
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
  });

  describe("settling", () => {
    it("waits for work before it blames the product", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "done");
      world.open.push("ingestion.upload");
      later(() => {
        world.open.length = 0;
        world.stored.models.push(bracket());
        world.show(cards("Gear", "Bracket"));
      });
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("waits for a derived output before it blames the product", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "done");
      world.unmade.push("derived thumbnail");
      later(() => {
        world.unmade.length = 0;
        world.stored.models.push(bracket());
        world.show(cards("Gear", "Bracket"));
      });
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("asks the installation nothing while the page is busy", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      const { work } = world.views;
      let asked = 0;
      world.views.work = () => {
        asked += 1;
        return work();
      };
      world.waits.page = "1 requests of the page";
      expect(await observer.check()).toMatchObject({ verdict: "inconclusive" });
      expect(asked).toBe(0);
    });
    it("reads nothing more once the page began a request", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      const { stored } = world.views;
      let begun = 0;
      let read = 0;
      world.views.activity = () => (begun += begun < 6 ? 1 : 0);
      world.views.stored = () => {
        read += 1;
        return stored();
      };
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
      expect(read).toBe(1);
    });
    it("lets a settled page catch up within the patience", async () => {
      const world = installation();
      const observer = await createObserver(world.views, { patienceMs: 5_000, timeoutMs: 10_000 });
      world.show(cards());
      later(() => world.show(cards("Gear")));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("reports what is wrong after the time of the product, however often it works", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.show(cards());
      const work = world.views.work;
      let looks = 0;
      world.views.work = async () => {
        looks += 1;
        return looks % 10 ? work() : { open: ["printing.dispatch"], failed: [] };
      };
      const withinMs = LIMITS.timeoutMs + 50;
      const verdict = await observer.check({ withinMs });
      expect(verdict).toMatchObject({ verdict: "disagrees" });
      expect(verdict.ms).toBeGreaterThanOrEqual(withinMs);
    });
    it("spends no patience on what never ends", async () => {
      const world = installation();
      const observer = await createObserver(world.views, { patienceMs: 60_000, timeoutMs: 90_000 });
      world.show(cards());
      const isLasting = (found: { kind: string }[]) =>
        found.every(({ kind }) => kind === "missing");
      const other = observer.check({ timeoutMs: 1_200, isLasting });
      expect(await other).toMatchObject({ verdict: "inconclusive" });
      const verdict = await observer.check({ isLasting: () => true });
      expect(verdict).toMatchObject({ verdict: "disagrees" });
    });
    it("reads again a page that was navigating", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.failure.read = new Unread("Execution context was destroyed");
      later(() => (world.failure.read = null));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
  });

  describe("what a Model, a collection and its user hold besides", () => {
    const mark = (sha256: string, more: Partial<Mark> = {}): Mark => ({
      sha256,
      label: "",
      status: "",
      notes: "",
      tags: [],
      recommended: false,
      ...more,
    });
    const files = [
      file("gear", "gear.gcode"),
      file("slice", "slice.gcode"),
      file("mesh", "mesh.stl"),
    ];
    const full = (kept: Partial<Kept> = {}, held = files) =>
      gear({
        files: held,
        kept: {
          source: "",
          marks: [mark("gear", { recommended: true }), mark("slice"), mark("mesh")].filter(
            ({ sha256 }) => held.some((one) => one.sha256 === sha256),
          ),
          trashedFiles: [],
          ...kept,
        },
      });
    const parts = { id: 1, path: "Parts", address: "parts", description: "", tags: [""].slice(1) };
    type Case = {
      name: string;
      intent: Intent;
      right: (stored: Stored) => void;
      wrong: (stored: Stored) => void;
      kind: Kind;
      about: string;
    };
    const setModel = (kept: Partial<Kept>, held?: Artifact[]) => (stored: Stored) =>
      void (stored.models = [full(kept, held)]);

    it.each<Case>([
      {
        name: "the status of a revision",
        intent: { do: "mark", model: "Gear", sha256: "slice", set: { status: "failed" } },
        right: setModel({
          marks: [
            mark("gear", { recommended: true }),
            mark("slice", { status: "failed" }),
            mark("mesh"),
          ],
        }),
        wrong: nothing,
        kind: "field-changed",
        about: "status of file slice.gcode of Gear",
      },
      {
        name: "the notes of another revision",
        intent: { do: "mark", model: "Gear", sha256: "slice", set: { status: "failed" } },
        right: setModel({
          marks: [
            mark("gear", { recommended: true }),
            mark("slice", { status: "failed" }),
            mark("mesh"),
          ],
        }),
        wrong: setModel({
          marks: [
            mark("gear", { recommended: true, notes: "Lost" }),
            mark("slice", { status: "failed" }),
            mark("mesh"),
          ],
        }),
        kind: "field-changed",
        about: "notes of file gear.gcode of Gear",
      },
      {
        name: "a second recommended revision",
        intent: { do: "mark", model: "Gear", sha256: "slice", set: { recommended: true } },
        right: setModel({
          marks: [mark("gear"), mark("slice", { recommended: true }), mark("mesh")],
        }),
        wrong: setModel({
          marks: [
            mark("gear", { recommended: true }),
            mark("slice", { recommended: true }),
            mark("mesh"),
          ],
        }),
        kind: "field-changed",
        about: "recommended of file gear.gcode of Gear",
      },
      {
        name: "no recommended revision after the last one went",
        intent: { do: "remove-file", model: "Gear", sha256: "gear" },
        right: setModel(
          { marks: [mark("slice", { recommended: true }), mark("mesh")] },
          files.slice(1),
        ),
        wrong: setModel({ marks: [mark("slice"), mark("mesh")] }, files.slice(1)),
        kind: "field-changed",
        about: "recommended files of Gear",
      },
      {
        name: "the tag of a file",
        intent: { do: "mark", model: "Gear", sha256: "mesh", set: { tags: ["petg"] } },
        right: setModel({
          marks: [
            mark("gear", { recommended: true }),
            mark("slice"),
            mark("mesh", { tags: ["petg"] }),
          ],
        }),
        wrong: nothing,
        kind: "field-changed",
        about: "tags of file mesh.stl of Gear",
      },
      {
        name: "the source of a Model",
        intent: { do: "link-source", model: "Gear", source: "https://example.com/" },
        right: setModel({ source: "https://example.com/" }),
        wrong: nothing,
        kind: "field-changed",
        about: "source of Gear",
      },
      {
        name: "a file that is in no trash",
        intent: { do: "trash-file", model: "Gear", sha256: "mesh" },
        right: setModel({ trashedFiles: [{ name: "mesh.stl", sha256: null }] }, files.slice(0, 2)),
        wrong: setModel({}, files.slice(0, 2)),
        kind: "field-changed",
        about: "trashed files of Gear",
      },
      {
        name: "the description of a collection",
        intent: { do: "about-collection", collection: "Parts", set: { description: "Few" } },
        right: (stored) => void (stored.collections = [{ ...parts, description: "Few" }]),
        wrong: nothing,
        kind: "field-changed",
        about: "description of collection Parts",
      },
      {
        name: "the tags of a collection",
        intent: { do: "about-collection", collection: "Parts", set: { tags: ["petg"] } },
        right: (stored) => void (stored.collections = [{ ...parts, tags: ["petg"] }]),
        wrong: nothing,
        kind: "field-changed",
        about: "tags of collection Parts",
      },
      {
        name: "the picture of a collection",
        intent: { do: "about-collection", collection: "Parts", set: { cover: "ab12" } },
        right: (stored) => void (stored.collections = [{ ...parts, cover: "ab12" }]),
        wrong: (stored) => void (stored.collections = [{ ...parts, cover: null }]),
        kind: "field-changed",
        about: "cover of collection Parts",
      },
      {
        name: "a new picture of a Model",
        intent: { do: "edit", models: ["Gear"], set: { cover: "new" } },
        right: (stored) => void (stored.models = [{ ...full(), cover: "ab12" }]),
        wrong: (stored) => void (stored.models = [{ ...full(), cover: null }]),
        kind: "field-changed",
        about: "cover of Gear",
      },
      {
        name: "a picture that a Model should have lost",
        intent: { do: "edit", models: ["Gear"], set: { cover: null } },
        right: (stored) => void (stored.models = [{ ...full(), cover: null }]),
        wrong: (stored) => void (stored.models = [{ ...full(), cover: "ab12" }]),
        kind: "field-changed",
        about: "cover of Gear",
      },
      {
        name: "a saved view",
        intent: { do: "rename-view", view: "old", to: "new" },
        right: (stored) => void (stored.views = ["new"]),
        wrong: (stored) => void (stored.views = ["old", "new"]),
        kind: "unexpected",
        about: "saved view old",
      },
    ])("judges $name", async ({ intent, right, wrong, kind, about }) => {
      const judged = async (change: (stored: Stored) => void) => {
        const world = installation();
        Object.assign(world.stored, { models: [full()], collections: [parts], views: ["old"] });
        const observer = await createObserver(world.views, LIMITS);
        observer.record(intent, "done");
        change(world.stored);
        const verdict = await observer.check({ reload: false });
        const found = verdict.verdict === "disagrees" ? verdict.discrepancies : [];
        return found.map(({ kind, subject }) => [kind, subject]);
      };
      expect(await judged(right)).toEqual([]);
      expect(await judged(wrong)).toEqual([[kind, about]]);
    });
    describe("of a new file", () => {
      const fresh = file("new", "new.gcode");
      const marksWith = (more: Partial<Mark>, old = true) => [
        mark("gear", { recommended: old }),
        mark("slice"),
        mark("mesh"),
        mark("new", { status: "needs_test", ...more }),
      ];
      const about = (what: string) => ["field-changed", what];
      const verdictOn = async (intent: Intent, now: Stored["models"]) => {
        const world = installation();
        world.stored.models = [full()];
        const observer = await createObserver(world.views, LIMITS);
        observer.record(intent, "done");
        world.stored.models = now;
        world.show(cards(...now.map(({ name }) => name)));
        const verdict = await observer.check({ reload: false });
        const found = verdict.verdict === "disagrees" ? verdict.discrepancies : [];
        return found.map(({ kind, subject }) => [kind, subject]);
      };

      it.each<{ how: string; marks: Mark[]; found: string[][] }>([
        { how: "in need of a test", marks: marksWith({}), found: [] },
        {
          how: "failed",
          marks: marksWith({ status: "failed" }),
          found: [about("status of file new.gcode of Gear")],
        },
        {
          how: "with a label",
          marks: marksWith({ label: "cut" }),
          found: [about("label of file new.gcode of Gear")],
        },
        {
          how: "with notes",
          marks: marksWith({ notes: "Seen" }),
          found: [about("notes of file new.gcode of Gear")],
        },
        {
          how: "with a tag",
          marks: marksWith({ tags: ["petg"] }),
          found: [about("tags of file new.gcode of Gear")],
        },
        {
          how: "as a second one to recommend",
          marks: marksWith({ recommended: true }),
          found: [about("recommended of file new.gcode of Gear")],
        },
      ])("judges a revision that arrives $how", async ({ marks, found }) => {
        const intent: Intent = { do: "add-file", model: "Gear", file: fresh };
        expect(await verdictOn(intent, [full({ marks }, [...files, fresh])])).toEqual(found);
      });

      it.each<{ how: string; kept: Partial<Kept>; found: string[][] }>([
        { how: "blank", kept: {}, found: [] },
        {
          how: "failed",
          kept: { marks: [mark("new", { status: "failed", recommended: true })] },
          found: [about("status of file new.gcode of Cap")],
        },
        {
          how: "with nothing to recommend",
          kept: { marks: [mark("new")] },
          found: [about("recommended files of Cap")],
        },
        {
          how: "with a source",
          kept: { source: "https://example.com/" },
          found: [about("source of Cap")],
        },
        {
          how: "with a file in its trash",
          kept: { trashedFiles: [{ name: "old.stl", sha256: null }] },
          found: [about("trashed files of Cap")],
        },
      ])("judges a Model that arrives $how", async ({ kept, found }) => {
        const { name, description, tags, collection, favorite } = gear();
        const details = { name, description, tags, collection, favorite };
        const cap = {
          ...full({ marks: [mark("new", { recommended: true })], ...kept }, [fresh]),
          name: "Cap",
          id: 9,
        };
        const intent: Intent = {
          do: "add-model",
          details: { ...details, name: "Cap" },
          files: [fresh],
        };
        expect(await verdictOn(intent, [full(), cap])).toEqual(found);
      });
    });

    it("remembers what was noted on a file in the trash of its Model", async () => {
      const world = installation();
      const tagged = mark("mesh", { tags: ["petg"] });
      const marks = [mark("gear", { recommended: true }), mark("slice")];
      world.stored.models = [full({ marks: [...marks, tagged] })];
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "trash-file", model: "Gear", sha256: "mesh" }, "done");
      const trashedFiles = [{ name: "mesh.stl", sha256: null }];
      setModel({ marks, trashedFiles }, files.slice(0, 2))(world.stored);
      await observer.check({ reload: false });
      observer.record({ do: "restore-file", model: "Gear", sha256: "mesh" }, "done");
      setModel({ marks: [...marks, mark("mesh")] })(world.stored);
      expect(await observer.check({ reload: false })).toMatchObject({
        discrepancies: [{ subject: "tags of file mesh.stl of Gear" }],
      });
    });
    it("remembers the bytes of a file in the trash of its Model", async () => {
      const world = installation();
      world.stored.models = [full()];
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "trash-file", model: "Gear", sha256: "mesh" }, "done");
      setModel(
        { trashedFiles: [{ name: "mesh.stl", sha256: null }] },
        files.slice(0, 2),
      )(world.stored);
      await observer.check({ reload: false });
      observer.record({ do: "restore-file", model: "Gear", sha256: "mesh" }, "done");
      setModel({}, [...files.slice(0, 2), file("other", "mesh.stl")])(world.stored);
      expect(kindsOf(await observer.check({ reload: false }))).toEqual(["bytes-changed"]);
    });
  });

  describe("documents", () => {
    const guide: StoredDocument = {
      id: 1,
      name: "guide",
      holds: "text",
      content: "One",
      collection: "Parts",
      model: null,
    };
    const sheet: StoredDocument = { ...guide, id: 2, name: "sheet", holds: "file", content: "aa" };
    const manual: StoredDocument = { ...guide, id: 3, name: "manual", collection: null, model: 1 };
    const inParts = { collection: "Parts" };
    const written = { name: "new", holds: "text" as const, content: "Two" };
    const all = [guide, sheet, manual];
    const holds = (documents: StoredDocument[], documentTrash: StoredDocument[] = []) => ({
      documents,
      documentTrash,
    });

    it.each<{
      what: string;
      intent: Intent;
      right: Partial<Stored>;
      wrong: Partial<Stored>;
      kind: Kind;
      about: string;
    }>([
      {
        what: "one written in a collection",
        intent: { do: "add-document", at: inParts, document: written },
        right: holds([...all, { ...guide, ...written, id: 4 }]),
        wrong: holds([...all, { ...guide, ...written, id: 4, collection: null }]),
        kind: "field-changed",
        about: "collection of document new",
      },
      {
        what: "one written with a Model",
        intent: { do: "add-document", at: { model: "Gear" }, document: written },
        right: holds([...all, { ...manual, ...written, id: 4 }]),
        wrong: holds(all),
        kind: "missing",
        about: "document new of Gear",
      },
      {
        what: "one written twice",
        intent: { do: "add-document", at: inParts, document: written },
        right: holds([...all, { ...guide, ...written, id: 4 }]),
        wrong: holds([...all, { ...guide, ...written, id: 4 }, { ...guide, ...written, id: 5 }]),
        kind: "duplicated",
        about: "document new",
      },
      {
        what: "a changed text",
        intent: { do: "edit-document", at: inParts, document: "guide", set: { content: "Two" } },
        right: holds([{ ...guide, content: "Two" }, sheet, manual]),
        wrong: holds(all),
        kind: "field-changed",
        about: "text of document guide",
      },
      {
        what: "a text lost with a new name",
        intent: { do: "edit-document", at: inParts, document: "guide", set: { name: "notes" } },
        right: holds([{ ...guide, name: "notes" }, sheet, manual]),
        wrong: holds([{ ...guide, name: "notes", content: "" }, sheet, manual]),
        kind: "field-changed",
        about: "text of document notes",
      },
      {
        what: "other bytes in a file",
        intent: { do: "edit-document", at: inParts, document: "guide", set: { content: "Two" } },
        right: holds([{ ...guide, content: "Two" }, sheet, manual]),
        wrong: holds([{ ...guide, content: "Two" }, { ...sheet, content: "bb" }, manual]),
        kind: "bytes-changed",
        about: "file of document sheet",
      },
      {
        what: "one that is deleted for good",
        intent: { do: "trash-document", at: { model: "Gear" }, document: "manual" },
        right: holds([guide, sheet], [manual]),
        wrong: holds([guide, sheet]),
        kind: "missing",
        about: "document manual of Gear",
      },
      {
        what: "one that is not deleted",
        intent: { do: "trash-document", at: inParts, document: "guide" },
        right: holds([sheet, manual], [guide]),
        wrong: holds(all),
        kind: "returned",
        about: "document guide",
      },
      {
        what: "the ones of a deleted collection",
        intent: { do: "delete-collection", collection: "Parts" },
        right: {
          ...holds(
            [manual],
            [
              { ...guide, collection: null },
              { ...sheet, collection: null },
            ],
          ),
          collections: [],
          trashedCollections: ["Parts"],
        },
        wrong: {
          ...holds([manual], [{ ...guide, collection: null }]),
          collections: [],
          trashedCollections: ["Parts"],
        },
        kind: "missing",
        about: "document sheet",
      },
    ])("judges $what", async ({ intent, right, wrong, kind, about }) => {
      const judged = async (after: Partial<Stored>) => {
        const world = installation();
        Object.assign(world.stored, holds(all));
        const observer = await createObserver(world.views, LIMITS);
        observer.record(intent, "done");
        Object.assign(world.stored, after);
        world.show();
        const verdict = await observer.check({ reload: false });
        const found = verdict.verdict === "disagrees" ? verdict.discrepancies : [];
        return found.map(({ kind, subject }) => [kind, subject]);
      };
      expect(await judged(right)).toEqual([]);
      expect(await judged(wrong)).toEqual([[kind, about]]);
    });
    it("knows the text of one that comes out of Trash", async () => {
      const world = installation();
      Object.assign(world.stored, holds(all));
      const observer = await createObserver(world.views, LIMITS);
      const at = { at: inParts, document: "guide" };
      observer.record({ do: "trash-document", ...at }, "done");
      Object.assign(world.stored, holds([sheet, manual], [guide]));
      expect(kindsOf(await observer.check({ reload: false }))).toEqual([]);
      observer.record({ do: "restore-document", ...at }, "done");
      Object.assign(world.stored, holds([{ ...guide, content: "" }, sheet, manual]));
      expect(kindsOf(await observer.check({ reload: false }))).toEqual(["field-changed"]);
    });
  });

  describe("a person at the browser", () => {
    const mine: StoredPerson = {
      ...kim,
      grants: [looks],
      models: [{ id: 1, name: "Gear", role: "view" }],
      collections: [{ id: 1, name: "Parts", role: "view" }],
    };
    const sharing = () => {
      const world = installation();
      const hidden = gear({ id: 2, name: "Hidden", files: [file("hidden")] });
      world.stored.models = [gear({ collection: "Parts" }), hidden];
      world.stored.people = [mine];
      world.show({ name: "tree", values: ["Parts", "Hidden"], complete: true });
      return world;
    };
    const tree = (...values: string[]): Fact => ({ name: "tree", values, complete: true });

    it("must not see what the one before them saw", async () => {
      const world = sharing();
      const observer = await createObserver(world.views, LIMITS);
      expect(kindsOf(await observer.check())).toEqual([]);
      observer.record({ do: "come-in", person: "kim" }, "done");
      expect(kindsOf(await observer.check())).toEqual(["page-disagrees"]);
      world.show(tree("Parts"));
      expect(kindsOf(await observer.check())).toEqual([]);
    });
    it("must not see what was taken from them while a page is open", async () => {
      const world = sharing();
      const observer = await createObserver(world.views, LIMITS);
      observer.record({ do: "come-in", person: "kim" }, "done");
      world.show(tree("Parts"));
      await observer.check();
      const taking: Intent = { do: "withdraw", person: "kim", collection: "Parts" };
      observer.record(taking, "done", "colleague");
      world.stored.people = [kim];
      expect(kindsOf(await observer.check())).toEqual(["page-disagrees"]);
      world.show(tree());
      expect(kindsOf(await observer.check())).toEqual([]);
    });
    it("must change nothing with what they may not do, which nobody has to be told", async () => {
      const world = sharing();
      const observer = await createObserver(world.views, LIMITS);
      const taken: Intent = { do: "edit", models: ["Hidden"], set: { name: "Taken" } };
      observer.record(taken, "refused", "colleague");
      expect(kindsOf(await observer.check())).toEqual([]);
      observer.record(taken, "refused", "colleague");
      world.stored.models[1].name = "Taken";
      world.show(tree("Parts", "Taken"));
      expect(kindsOf(await observer.check())).toEqual(["refused-but-changed"]);
    });
  });

  describe("a page that never settles", () => {
    const waiting = async (spoil: (world: World) => void) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      Object.assign(world.waits, {
        page: "1 requests of the page",
        unended: { found: "GET / is not answered", request: 1 },
      });
      spoil(world);
      return observer.check();
    };
    it("is told from one that waits for the installation", async () => {
      expect(await waiting(nothing)).toMatchObject({
        reason: "unsettled",
        unended: "GET / is not answered",
      });
    });
    it.each<{ cause: string; spoil: (world: World) => void }>([
      { cause: "the installation works", spoil: ({ open }) => open.push("preview") },
      { cause: "an output is not made", spoil: ({ unmade }) => unmade.push("derived preview") },
      {
        cause: "the installation does not answer",
        spoil: ({ failure }) => (failure.read = new Unreachable("models did not answer")),
      },
      {
        cause: "the page makes other requests",
        spoil: ({ views }) => {
          let asked = 0;
          views.unended = () => ({ found: `GET /${(asked += 1)} is not answered`, request: 1 });
        },
      },
      {
        cause: "the page asks the same once more after each answer",
        spoil: ({ views }) => {
          let request = 0;
          views.unended = () => ({ found: "GET / is not answered", request: (request += 1) });
        },
      },
      { cause: "nothing is known to be open", spoil: ({ waits }) => (waits.unended = null) },
    ])("is no such page while $cause", async ({ spoil }) => {
      expect(await waiting(spoil)).toMatchObject({ verdict: "inconclusive", unended: null });
    });
  });

  describe("inconclusive checks", () => {
    const endless = new Promise<never>(() => undefined);
    it.each<{ cause: string; break: (world: World) => void; reason: string }>([
      {
        cause: "work never ends",
        break: ({ open }) => open.push("preview"),
        reason: "unsettled",
      },
      {
        cause: "a page request never ends",
        break: ({ waits }) => (waits.page = "1 requests of the page"),
        reason: "unsettled",
      },
      {
        cause: "a view never answers",
        break: ({ views }) => (views.shown = () => endless),
        reason: "unsettled",
      },
      {
        cause: "a service is gone",
        break: ({ failure }) => (failure.read = new Unreachable("models did not answer")),
        reason: "unreachable",
      },
      {
        cause: "the browser is gone",
        break: ({ failure }) => {
          failure.read = new Error("Target closed");
          failure.lost = true;
        },
        reason: "browser-lost",
      },
    ])("gives no verdict when $cause", async ({ break: spoil, reason }) => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      spoil(world);
      expect(await observer.check()).toMatchObject({ verdict: "inconclusive", reason });
    });
    it("says that the browser is gone although its page still waits", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.waits.page = "1 requests of the page";
      world.failure.lost = true;
      expect(await observer.check()).toMatchObject({ reason: "browser-lost" });
    });
    it("gives no verdict when time ends before the patience does", async () => {
      const world = installation();
      const observer = await createObserver(world.views, { patienceMs: 5_000, timeoutMs: 100 });
      world.stored.models = [];
      expect(await observer.check()).toMatchObject({
        verdict: "inconclusive",
        reason: "unsettled",
      });
    });
    it("does not load a page again once the check has ended", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      let visits = 0;
      const { reloaded, shown } = world.views;
      const answer = Promise.withResolvers<void>();
      world.views.reloaded = () => {
        visits += 1;
        return reloaded();
      };
      world.views.shown = () => answer.promise.then(shown);
      expect(await observer.check()).toMatchObject({ verdict: "inconclusive" });
      answer.resolve();
      await new Promise(setImmediate);
      await new Promise(setImmediate);
      expect(visits).toBe(0);
    });
    it("judges the same action in the next check", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      observer.record(add, "done");
      world.open.push("ingestion.upload");
      expect(await observer.check()).toMatchObject({ verdict: "inconclusive" });
      world.open.length = 0;
      expect(kindsOf(await observer.check())).toEqual(["missing"]);
    });
  });

  it("reports a stored defect once", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.stored.models = [gear({ description: "Changed" })];
    expect(kindsOf(await observer.check())).toEqual(["field-changed"]);
    expect(await observer.check()).toMatchObject({ verdict: "agrees" });
  });
  it("judges how complete a page loaded again is", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.reload.absent = ["total"];
    expect(kindsOf(await observer.check())).toEqual(["page-incomplete"]);
  });
  it("waits longer when one check asks for it", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.show();
    later(() => world.show(cards("Gear")));
    expect(await observer.check({ patienceMs: 5_000, timeoutMs: 5_000 })).toMatchObject({
      verdict: "agrees",
    });
  });
  it("says what it holds true after a verdict", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    observer.record(add, "done");
    world.stored.models.push(bracket());
    world.show(cards("Gear", "Bracket"));
    await observer.check();
    const { world: held, stored } = observer.state();
    expect(held.models.map(({ id, name }) => [id, name])).toEqual([
      [1, "Gear"],
      [2, "Bracket"],
    ]);
    expect(stored.models).toHaveLength(2);
  });
  it("reads every byte again unless it is asked to be quick", async () => {
    const world = installation();
    const reads: (boolean | undefined)[] = [];
    const views = {
      ...world.views,
      stored: async (quick?: boolean) => {
        reads.push(quick);
        return world.views.stored();
      },
    };
    const observer = await createObserver(views, { ...LIMITS, quick: true });
    await observer.check();
    await observer.check({ quick: false });
    expect(reads).toEqual([true, true, false]);
  });
  it("reads only the printers while it waits for one", async () => {
    const world = installation();
    const machine = (drained: boolean) => ({
      id: 1,
      name: "Voron",
      status: "ready",
      drained,
      asks: false,
      does: "ready" as const,
      prints: null,
      received: [],
      runs: [],
    });
    world.stored.workshop = { machines: [machine(false)], prints: [] };
    let [reads, waits] = [0, 0];
    const views: Views = {
      ...world.views,
      stored: async () => {
        reads += 1;
        return world.views.stored();
      },
      printing: async () => {
        waits += 1;
        if (waits < 3) return { machines: [machine(false)], prints: [] };
        world.stored.workshop = { machines: [machine(true)], prints: [] };
        return world.stored.workshop;
      },
    };
    const observer = await createObserver(views, LIMITS);
    observer.record({ do: "drain-printer", printer: "Voron", on: true }, "done");
    expect(kindsOf(await observer.check({ withinMs: 5_000 }))).toEqual([]);
    expect([reads, waits]).toEqual([3, 3]);
  });
  it("names the page facts it judged", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.page.address = "/statistics";
    world.show();
    expect(await observer.check()).toMatchObject({ judged: ["api", "printer", "browser"] });
  });
});

describe("the status that a print gives", () => {
  type Statuses = Record<"printed" | "copy" | "elsewhere", string>;
  const FILES = { printed: 1, copy: 2, elsewhere: 3 };
  const PRINT = 9;
  const bytes = { name: "gear.gcode", sha256: "gear" };
  const nobody: Statuses = { printed: "", copy: "", elsewhere: "" };

  const holding = (id: number, name: string, held: number[], status: string[]): StoredModel => ({
    id,
    name,
    description: "",
    tags: [],
    collection: null,
    favorite: false,
    files: held.map(() => bytes),
    fileIds: held,
    gcodes: held.length,
    kept: {
      source: "",
      marks: held.map((id, at) => ({
        file: id,
        sha256: bytes.sha256,
        label: "",
        status: status[at],
        notes: "",
        tags: [],
        recommended: false,
      })),
      trashedFiles: [],
    },
  });
  const library = ({ printed, copy, elsewhere }: Statuses): Stored => ({
    models: [
      holding(1, "Gear", [FILES.printed, FILES.copy], [printed, copy]),
      holding(2, "Twin", [FILES.elsewhere], [elsewhere]),
    ],
    trash: [],
    collections: [],
    trashedCollections: [],
  });
  const nothing: Known = {
    models: [],
    trash: [],
    purged: [],
    collections: [],
    trashedCollections: [],
    orders: [],
  };

  const plain = (statuses: Statuses, isOver: boolean): Stored => ({
    ...library(statuses),
    finished: isOver ? [{ id: PRINT, fileId: FILES.printed }] : [],
  });
  const bench = (statuses: Statuses, isOver: boolean): Stored => ({
    ...library(statuses),
    workshop: {
      machines: [
        {
          id: 1,
          name: "Voron",
          status: isOver ? "ready" : "printing",
          drained: false,
          asks: false,
          does: isOver ? "ready" : "printing",
          prints: isOver ? null : bytes.sha256,
          received: [],
          runs: isOver ? [{ id: "1", seconds: 60, whole: 60, mm: 400 }] : [],
        },
      ],
      prints: [
        {
          id: PRINT,
          file: bytes,
          fileId: FILES.printed,
          printer: "Voron",
          state: isOver ? "completed" : "printing",
          gate: "none",
          priority: "normal",
          outside: false,
          canRetry: false,
          seconds: isOver ? 60 : null,
          run: isOver ? "1" : null,
        },
      ],
    },
  });
  const installations: {
    where: string;
    stored: (statuses: Statuses, isOver: boolean) => Stored;
    intent: Intent;
  }[] = [
    { where: "any installation", stored: plain, intent: order(true) },
    {
      where: "a workshop",
      stored: bench,
      intent: { do: "happen", printer: "Voron", what: "finish", file: null },
    },
  ];

  describe.each(installations)("in $where", ({ stored, intent }) => {
    const printing = (before: Statuses) =>
      apply(adopt(nothing, stored(before, false)), intent.do === "print" ? order(true) : intent);
    const wrong = (world: Known, now: Stored) =>
      compareStored(world, now).map(({ subject, found }) => `${subject}: ${found}`);
    const STATUS = "status of file gear.gcode of";

    it.each([
      { before: "", after: "known_good", reports: [] },
      { before: "needs_test", after: "known_good", reports: [] },
      { before: "failed", after: "failed", reports: [] },
      { before: "", after: "", reports: [`${STATUS} Gear: ""`] },
      { before: "", after: "failed", reports: [`${STATUS} Gear: "failed"`] },
      { before: "failed", after: "known_good", reports: [`${STATUS} Gear: "known_good"`] },
    ])("goes from '$before' to '$after' with $reports.length reports", (one) => {
      const world = printing({ ...nobody, printed: one.before });
      expect(wrong(world, stored({ ...nobody, printed: one.after }, true))).toEqual(one.reports);
    });

    it.each([
      {
        name: "the same bytes in another Model instead",
        after: { ...nobody, elsewhere: "known_good" },
        reports: [`${STATUS} Gear: ""`, `${STATUS} Twin: "known_good"`],
      },
      {
        name: "the copies in both Models",
        after: { printed: "known_good", copy: "", elsewhere: "known_good" },
        reports: [`${STATUS} Twin: "known_good"`],
      },
      {
        name: "both copies in one Model",
        after: { printed: "known_good", copy: "known_good", elsewhere: "" },
        reports: [`${STATUS} Gear: "known_good"`],
      },
      {
        name: "the other copy in the Model",
        after: { ...nobody, copy: "known_good" },
        reports: [`${STATUS} Gear: ""`, `${STATUS} Gear: "known_good"`],
      },
    ])("is reported on $name", ({ after, reports }) => {
      expect(wrong(printing(nobody), stored(after, true))).toEqual(reports);
    });

    it.each([{ status: "" }, { status: "needs_test" }])(
      "does not excuse a later '$status' that was not saved",
      ({ status }) => {
        const good = { ...nobody, printed: "known_good" };
        const over = adopt(printing(nobody), stored(good, true));
        const judged = apply(over, {
          do: "mark",
          model: "Gear",
          sha256: bytes.sha256,
          set: { status },
        });
        const kept = { ...nobody, printed: status, copy: status };
        expect(wrong(judged, stored({ ...kept, printed: "known_good" }, true))).toEqual([
          `${STATUS} Gear: "known_good"`,
        ]);
        expect(wrong(judged, stored(kept, true))).toEqual([]);
      },
    );
  });

  it("is reported on a file that was only sent", () => {
    const world = apply(adopt(nothing, plain(nobody, false)), order(false));
    const after = plain({ ...nobody, printed: "known_good" }, true);
    expect(compareStored(world, after)).toHaveLength(1);
  });
});
