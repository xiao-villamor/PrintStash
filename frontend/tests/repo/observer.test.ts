/**
 * The observer judges the product for explorers, so a wrong view must be named and a right
 * one must raise nothing. Each kind of discrepancy is fed through the public interface.
 */
import { afterEach, describe, expect, it } from "vitest";
import { ReadFailed, Unreachable } from "../e2e-real/observer/api";
import {
  KINDS,
  type Fact,
  type Kind,
  type Problem,
  type Shown,
  type Stored,
  type StoredModel,
} from "../e2e-real/observer/judge";
import { createObserver, Unread, type Observer, type Views } from "../e2e-real/observer/observer";
import type { Details, Intent } from "../e2e-real/observer/world";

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
  ...changes,
});
const cards = (...values: string[]): Fact => ({ name: "cards", values, complete: true });

type Reload = { [View in "facts" | "absent"]: Shown[View] | null };
type Failure = { read: Error | null; lost: boolean };
type Waits = { page: string | null };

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
  const waits: Waits = { page: null };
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
    work: async () => ({ open: [...open], failed: [...failed] }),
    waiting: () => waits.page,
    activity: () => 0,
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
const failedRead: Problem = {
  kind: "request",
  method: "GET",
  address: "/api/v1/models",
  reason: "status 500",
  notices: 0,
  recovered: false,
};
const received = (world: World, sha256: string, ...commands: string[]) => {
  world.printer.files.push({ path: `${sha256}.gcode`, sha256, fresh: true });
  world.printer.commands.push(...commands);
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
      failure.read = new ReadFailed("/api/v1/models answered 500");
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
    it("lets a settled page catch up within the patience", async () => {
      const world = installation();
      const observer = await createObserver(world.views, { patienceMs: 5_000, timeoutMs: 10_000 });
      world.show(cards());
      later(() => world.show(cards("Gear")));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
    });
    it("reads again a page that was navigating", async () => {
      const world = installation();
      const observer = await createObserver(world.views, LIMITS);
      world.failure.read = new Unread("Execution context was destroyed");
      later(() => (world.failure.read = null));
      expect(await observer.check()).toMatchObject({ verdict: "agrees" });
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
  it("names the page facts it judged", async () => {
    const world = installation();
    const observer = await createObserver(world.views, LIMITS);
    world.page.address = "/statistics";
    world.show();
    expect(await observer.check()).toMatchObject({ judged: ["api", "printer", "browser"] });
  });
});
