/**
 * The observer's judgement of printers and prints. A print that nobody asked for, that is made
 * twice or that is made of other bytes costs material and may hurt a machine, so each of these
 * must be reported, and a healthy queue that takes its time must not.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { artifact } from "../e2e-real/explorer/files";
import { given } from "../e2e-real/explorer/printing/stock";
import {
  advance,
  results,
  type Artifact,
  type Intent,
  type Mark,
  type Model,
  type World,
} from "../e2e-real/observer/world";
import {
  TURN_MS,
  worked,
  type Print,
  type Receipt,
  type Workshop,
  type WorkshopIntent,
} from "../e2e-real/observer/workshop";
import {
  adoptWorkshop,
  compareWorkshop,
  type StoredMachine,
  type StoredPrint,
  type StoredWorkshop,
} from "../e2e-real/observer/workshop-judge";

const NOW = 1_000_000;
const library = {
  models: [],
  trash: [],
  purged: [],
  collections: [],
  trashedCollections: [],
  orders: [],
};
const wedge = artifact("wedge.gcode");
const clamp = artifact("clamp.gcode");
const anvil = artifact("anvil.gcode");

const mark = ({ sha256 }: Artifact, status = ""): Mark => ({
  sha256,
  label: "",
  status,
  notes: "",
  tags: [],
  recommended: true,
});
const nameOf = ({ name }: Artifact) => name.split(".")[0];
const modelOf = (file: Artifact, status = ""): Model => ({
  id: 1,
  name: nameOf(file),
  description: "",
  tags: [],
  collection: null,
  favorite: false,
  files: [file],
  kept: { source: "", marks: [mark(file, status)], trashedFiles: [] },
});
const models = [wedge, clamp, anvil].map((file) => modelOf(file));

const machine = (name: string, changes: Partial<StoredMachine> = {}): StoredMachine => ({
  id: name === "Voron" ? 1 : 2,
  name,
  status: "ready",
  drained: false,
  asks: name === "Prusa",
  does: "ready",
  prints: null,
  received: [],
  runs: [],
  ...changes,
});
const print = (id: number, file: Artifact, changes: Partial<StoredPrint> = {}): StoredPrint => ({
  id,
  file,
  fileId: id,
  printer: "Voron",
  state: "queued",
  gate: "none",
  priority: "normal",
  outside: false,
  canRetry: false,
  seconds: null,
  run: null,
  ...changes,
});
const wedgeRun = { id: "1", seconds: 60, whole: 60, mm: 400 };
const wedgeDone = print(1, wedge, { state: "completed", run: "1", seconds: 60 });
const orders = ({ sha256 }: Artifact) => [
  { command: "upload", sha256 },
  { command: "start", sha256 },
];
const printing = (file: Artifact, changes: Partial<StoredMachine> = {}) =>
  machine("Voron", {
    status: "printing",
    does: "printing",
    prints: file.sha256,
    received: orders(file),
    ...changes,
  });

const busy: StoredWorkshop = {
  machines: [printing(wedge), machine("Prusa")],
  prints: [print(1, wedge, { state: "printing" }), print(2, clamp), print(3, anvil)],
};
const freed: StoredWorkshop = {
  machines: [machine("Voron", { received: orders(wedge), runs: [wedgeRun] }), machine("Prusa")],
  prints: [wedgeDone, print(2, clamp), print(3, anvil)],
};
const next: StoredWorkshop = {
  machines: [
    printing(clamp, { received: [...orders(wedge), ...orders(clamp)], runs: [wedgeRun] }),
    machine("Prusa"),
  ],
  prints: [wedgeDone, print(2, clamp, { state: "printing" }), print(3, anvil)],
};
const idle: StoredWorkshop = { machines: [machine("Voron"), machine("Prusa")], prints: [] };

const known = (stored: StoredWorkshop, now = NOW): Workshop => {
  const workshop = adoptWorkshop(undefined, stored, models, now);
  if (!workshop) throw new Error("There is a workshop");
  return workshop;
};
const after = (stored: StoredWorkshop, ...intents: WorkshopIntent[]): Workshop =>
  intents.reduce((workshop, intent) => worked(workshop, intent, NOW)[0], known(stored));
const found = (workshop: Workshop, stored: StoredWorkshop, now = NOW, held = models) =>
  compareWorkshop(workshop, stored, held, now).map(({ kind, subject }) => `${kind} ${subject}`);

const finish: WorkshopIntent = { do: "happen", printer: "Voron", what: "finish", file: null };
const wait: WorkshopIntent = { do: "await-printer", printer: "Voron" };
const queue = (file: Artifact, copies = 1): WorkshopIntent => ({
  do: "queue-print",
  model: nameOf(file),
  file,
  printer: "Voron",
  copies,
  priority: "normal",
});
const send = (file: Artifact, start: boolean): WorkshopIntent => ({
  do: "send-print",
  model: nameOf(file),
  file,
  printer: "Voron",
  start,
});
const connect = (line: "up" | "down"): WorkshopIntent => ({
  do: "connect",
  printer: "Voron",
  line,
});

describe("an installation that lost its printers", () => {
  const missing = ["missing printer Voron", "missing printer Prusa"];
  it.each([
    { name: "holds an empty workshop", stored: { machines: [], prints: [] } },
    { name: "holds none", stored: undefined },
  ])("is reported when it $name", ({ stored }) => {
    const kinds = compareWorkshop(known(idle), stored, models, NOW);
    expect(kinds.map(({ kind, subject }) => `${kind} ${subject}`)).toEqual(missing);
  });
  it("is not expected to have any if it never had", () => {
    expect(compareWorkshop(undefined, undefined, models, NOW)).toEqual([]);
  });
});

describe("a healthy workshop", () => {
  it.each([
    { name: "that nobody touches", workshop: known(busy), stored: busy },
    { name: "whose queue has not gone on yet", workshop: after(busy, finish), stored: freed },
    { name: "whose queue has gone on", workshop: after(busy, finish), stored: next },
    { name: "whose queue went on in its time", workshop: after(busy, finish, wait), stored: next },
  ])("is accepted $name", ({ workshop, stored }) => {
    expect(found(workshop, stored)).toEqual([]);
  });
  it("may begin any of several copies", () => {
    const stored: StoredWorkshop = {
      machines: [printing(wedge), machine("Prusa")],
      prints: [print(1, wedge), print(2, wedge, { state: "printing" })],
    };
    expect(found(after(idle, queue(wedge, 2)), stored)).toEqual([]);
  });
  it("may take a while to notice that a printer is gone", () => {
    const gone = { ...busy, machines: [printing(wedge, { status: "offline" }), machine("Prusa")] };
    const workshop = after(busy, connect("down"));
    expect(found(workshop, busy)).toEqual([]);
    expect(found(workshop, gone, NOW + TURN_MS + 1)).toEqual([]);
  });
  it("may not know what a printer did out of its reach", () => {
    const stored: StoredWorkshop = {
      ...busy,
      machines: [
        machine("Voron", { status: "offline", received: orders(wedge) }),
        machine("Prusa"),
      ],
    };
    expect(found(after(busy, connect("down"), finish), stored)).toEqual([]);
  });
});

describe("a wrong print", () => {
  const begun = (...received: StoredMachine["received"]): StoredWorkshop => ({
    ...next,
    machines: [printing(clamp, { received: [...orders(wedge), ...received] }), machine("Prusa")],
  });
  it.each<{ name: string; workshop: Workshop; stored: StoredWorkshop; reported: string }>([
    {
      name: "that starts twice",
      workshop: after(busy, finish),
      stored: begun(...orders(clamp), orders(clamp)[1]),
      reported: "command-extra start on Voron",
    },
    {
      name: "that is sent with other bytes",
      workshop: after(busy, finish),
      stored: begun(orders(anvil)[0], orders(clamp)[1]),
      reported: "command-wrong-file upload on Voron",
    },
    {
      name: "that never reaches the printer",
      workshop: after(busy, finish),
      stored: begun(),
      reported: "command-missing start on Voron",
    },
    {
      name: "that nobody asked for",
      workshop: known(idle),
      stored: { ...idle, machines: [printing(anvil), machine("Prusa")] },
      reported: "command-extra start on Voron",
    },
    {
      name: "that is on the table instead of the one chosen",
      workshop: known(busy),
      stored: { ...busy, machines: [printing(anvil), machine("Prusa")] },
      reported: "command-wrong-file start on Voron",
    },
    {
      name: "that skips the queue",
      workshop: after(busy, finish),
      stored: {
        machines: [
          printing(anvil, { received: [...orders(wedge), ...orders(anvil)] }),
          machine("Prusa"),
        ],
        prints: [freed.prints[0], print(2, clamp), print(3, anvil, { state: "printing" })],
      },
      reported: "command-extra start on Voron",
    },
    {
      name: "that starts over a paused one",
      workshop: after(
        { ...busy, machines: [printing(wedge), machine("Prusa")] },
        { do: "happen", printer: "Voron", what: "pause", file: null },
        send(clamp, true),
      ),
      stored: {
        machines: [
          printing(clamp, { received: [...orders(wedge), ...orders(clamp)] }),
          machine("Prusa"),
        ],
        prints: [
          print(1, wedge, { state: "paused" }),
          print(4, clamp, { state: "printing" }),
          ...busy.prints.slice(1),
        ],
      },
      reported: "command-extra start on Voron",
    },
    {
      name: "that starts before its printer is released",
      workshop: known({
        ...freed,
        prints: [{ ...freed.prints[0], gate: "pending" }, ...freed.prints.slice(1)],
      }),
      stored: next,
      reported: "command-extra start on Voron",
    },
    {
      name: "that starts on a drained printer",
      workshop: after(freed, { do: "drain-printer", printer: "Voron", on: true }),
      stored: {
        ...next,
        machines: [{ ...next.machines[0], drained: true }, next.machines[1]],
      },
      reported: "command-extra start on Voron",
    },
  ])("is reported $name", ({ workshop, stored, reported }) => {
    expect(found(workshop, stored)).toContain(reported);
  });
  it("is reported if its file was deleted before its turn", () => {
    const held = models.filter(({ name }) => name !== "clamp");
    expect(found(after(busy, finish), next, NOW, held)).toContain("command-extra start on Voron");
  });
});

describe("the start of a journey", () => {
  const start = (prusa: Partial<StoredMachine>, prints: StoredPrint[]): StoredWorkshop => ({
    machines: [
      printing(wedge),
      machine("Prusa", { received: orders(anvil), runs: [wedgeRun], ...prusa }),
    ],
    prints: [
      print(1, wedge, { state: "printing" }),
      print(2, anvil, {
        printer: "Prusa",
        state: "completed",
        gate: "pending",
        run: "1",
        seconds: 60,
      }),
      print(3, clamp),
      ...prints,
    ],
  });
  const behind = (changes: Partial<StoredPrint> = {}) =>
    print(4, wedge, { printer: "Prusa", ...changes });
  const wrong = (stored: StoredWorkshop) => {
    const [intent] = given("busy");
    if (intent.do !== "set-up") throw new Error("The start sets up a workshop");
    return found(intent.workshop, stored);
  };

  it("is as it was set up", () => {
    expect(wrong(start({}, [behind()]))).toEqual([]);
  });
  it("is reported if a print began on a printer that nobody released", () => {
    const began = {
      status: "printing",
      does: "printing" as const,
      prints: wedge.sha256,
      received: [...orders(anvil), ...orders(wedge)],
    };
    expect(wrong(start(began, [behind({ state: "printing" })]))).toContain(
      "command-extra start on Prusa",
    );
  });
  it("is reported if a print is missing", () => {
    expect(wrong(start({}, []))).toEqual(["missing print of wedge.gcode on Prusa"]);
  });
});

describe("a printer that is busy", () => {
  const begin: WorkshopIntent = { do: "start-file", file: clamp, printer: "Voron" };
  const refusal = { command: "refused start", sha256: clamp.sha256 };
  const failed = print(4, clamp, { state: "failed" });
  const asked = (stored: StoredWorkshop, intent: WorkshopIntent = begin) => {
    const action = { intent };
    const world: World = { ...library, workshop: known(busy) };
    return advance([{ world, landed: new Set() }], action, "done")
      .filter(({ world: { workshop } }) => workshop && !found(workshop, stored).length)
      .map(({ landed }) => landed.has(action));
  };
  it.each<{ name: string; received: Receipt[]; prints: StoredPrint[]; reported: string }>([
    {
      name: "a print that failed",
      received: orders(wedge),
      prints: [...busy.prints, failed],
      reported: "duplicated print of clamp.gcode on Voron",
    },
    {
      name: "a file that was sent first",
      received: [...orders(wedge), ...orders(clamp).slice(0, 1)],
      prints: busy.prints,
      reported: "command-extra upload on Voron",
    },
    {
      name: "a start that it had to refuse",
      received: [...orders(wedge), refusal],
      prints: busy.prints,
      reported: "command-extra refused start on Voron",
    },
  ])("is not asked for a start, so $name is reported", ({ received, prints, reported }) => {
    const stored = { machines: [printing(wedge, { received }), machine("Prusa")], prints };
    for (const intent of [begin, send(clamp, true)])
      for (const workshop of worked(known(busy), intent, NOW))
        expect(found(workshop, stored)).toEqual([reported]);
  });
  it("keeps a print that is paused", () => {
    const paused = after(busy, { do: "control-print", printer: "Voron", control: "pause" });
    const received = [...orders(wedge), { command: "pause", sha256: "" }, ...orders(clamp)];
    const replaced = {
      machines: [printing(clamp, { received }), machine("Prusa")],
      prints: [...busy.prints, print(4, clamp, { state: "printing" })],
    };
    for (const workshop of worked(paused, begin, NOW))
      expect(found(workshop, replaced)).toEqual(
        expect.arrayContaining([
          "field-changed what Voron does",
          "field-changed what Voron prints",
          "command-extra start on Voron",
        ]),
      );
  });
  it.each([
    { name: "a file that it holds", intent: begin },
    { name: "a file of a Model", intent: send(clamp, true) },
    { name: "the file that it prints", intent: send(wedge, true) },
    { name: "the file that it prints, without a start", intent: send(wedge, false) },
  ])("has not taken $name when nothing came of it, so its user must be told", ({ intent }) => {
    expect(asked(busy, intent)).toEqual([false]);
  });
  it("keeps the file that it prints", () => {
    const received = [...orders(wedge), { command: "refused upload", sha256: wedge.sha256 }];
    const machines = [printing(wedge, { received }), machine("Prusa")];
    const again = print(4, wedge, { state: "failed" });
    expect(asked({ machines, prints: [...busy.prints, again] }, send(wedge, false))).toEqual([
      true,
    ]);
  });
  it("must not begin it", () => {
    const received = [...orders(wedge), orders(clamp)[1]];
    const stored = {
      machines: [printing(clamp, { received }), machine("Prusa")],
      prints: [...busy.prints, print(4, clamp, { state: "printing" })],
    };
    for (const workshop of worked(known(busy), begin, NOW))
      expect(found(workshop, stored)).toContain("command-extra start on Voron");
  });
});

describe("a queue", () => {
  it.each<{ name: string; workshop: Workshop; stored: StoredWorkshop; reported: string }>([
    {
      name: "that loses a print",
      workshop: known(busy),
      stored: { ...busy, prints: busy.prints.slice(0, 2) },
      reported: "missing print of anvil.gcode on Voron",
    },
    {
      name: "that repeats a print",
      workshop: known(busy),
      stored: { ...busy, prints: [...busy.prints, print(4, anvil)] },
      reported: "duplicated print of anvil.gcode on Voron",
    },
    {
      name: "that holds a print of its own",
      workshop: known(idle),
      stored: { ...idle, prints: [print(4, anvil)] },
      reported: "unexpected print of anvil.gcode on Voron",
    },
    {
      name: "that changes its order",
      workshop: known(busy),
      stored: { ...busy, prints: [busy.prints[0], busy.prints[2], busy.prints[1]] },
      reported: "field-changed queue of Voron",
    },
    {
      name: "that never goes on",
      workshop: after(busy, finish, wait),
      stored: freed,
      reported: "command-missing start on Voron",
    },
  ])("is reported $name", ({ workshop, stored, reported }) => {
    expect(found(workshop, stored, NOW + 1)).toContain(reported);
  });
  it("must go on by itself in a while", () => {
    expect(found(known(freed), freed, NOW + TURN_MS)).toEqual([]);
    expect(found(known(freed), freed, NOW + TURN_MS + 1)).toEqual([
      "command-missing start on Voron",
    ]);
  });
});

describe("a print that is tried again", () => {
  const failed = print(1, wedge, { state: "failed", canRetry: true, run: "1", seconds: 60 });
  const cleared: StoredWorkshop = { ...freed, prints: [failed, print(2, clamp), print(3, anvil)] };
  const again: WorkshopIntent = {
    do: "retry-print",
    print: { file: "wedge.gcode", printer: "Voron" },
  };
  const taking = (file: Artifact, ...prints: StoredPrint[]): StoredWorkshop => ({
    machines: [
      printing(file, { received: [...orders(wedge), ...orders(file)], runs: [wedgeRun] }),
      machine("Prusa"),
    ],
    prints,
  });

  it("may go first or leave the turn to the next one", () => {
    const first = taking(
      wedge,
      print(1, wedge, { state: "printing" }),
      print(2, clamp),
      print(3, anvil),
    );
    const last = taking(
      clamp,
      print(1, wedge),
      print(2, clamp, { state: "printing" }),
      print(3, anvil),
    );
    expect(found(after(cleared, again), first)).toEqual([]);
    expect(found(after(cleared, again), last)).toEqual([]);
  });
  it("does not let another one jump the queue", () => {
    const jumped = taking(
      anvil,
      print(1, wedge),
      print(2, clamp),
      print(3, anvil, { state: "printing" }),
    );
    expect(found(after(cleared, again), jumped)).toContain("command-extra start on Voron");
  });
  it("waits behind one that is more urgent", () => {
    const rush = { ...cleared, prints: [failed, print(2, clamp, { priority: "rush" })] };
    const jumped = taking(
      wedge,
      print(1, wedge, { state: "printing" }),
      print(2, clamp, { priority: "rush" }),
    );
    expect(found(after(rush, again), jumped)).toContain("command-extra start on Voron");
  });
});

describe("a start whose answer is lost", () => {
  const mute: WorkshopIntent = { do: "connect", printer: "Voron", line: "mute" };
  const lost: StoredWorkshop = {
    machines: [printing(clamp), machine("Prusa")],
    prints: [print(2, clamp, { state: "unknown" }), print(3, anvil)],
  };
  const waiting = after(idle, mute, queue(clamp), queue(anvil));
  const settled: StoredWorkshop = {
    machines: [machine("Voron", { received: orders(clamp), runs: [wedgeRun] }), machine("Prusa")],
    prints: [print(2, clamp, { state: "completed", run: "1", seconds: 60 }), print(3, anvil)],
  };

  it("is accepted as unknown while the printer works", () => {
    expect(found(waiting, lost)).toEqual([]);
    expect(
      found(after(idle, mute, send(clamp, true)), { ...lost, prints: [lost.prints[0]] }),
    ).toEqual([]);
  });
  it("must not be told as a print that failed", () => {
    const failed = { ...lost, prints: [print(2, clamp, { state: "failed" }), print(3, anvil)] };
    expect(found(waiting, failed)).toEqual([
      "field-changed state of print of clamp.gcode on Voron",
    ]);
  });
  it("must not lead to a second start", () => {
    const again = [...orders(clamp), ...orders(clamp)];
    const stored = { ...lost, machines: [printing(clamp, { received: again }), machine("Prusa")] };
    expect(found(waiting, stored)).toContain("command-extra start on Voron");
    expect(found(known(lost), stored)).toContain("command-extra start on Voron");
  });
  it("must not let the next print begin", () => {
    const received = [...orders(clamp), ...orders(anvil)];
    const stored = {
      machines: [printing(anvil, { received }), machine("Prusa")],
      prints: [lost.prints[0], print(3, anvil, { state: "printing" })],
    };
    expect(found(known(lost), stored)).toContain("command-extra start on Voron");
  });
  it("is settled by the history of the printer in a while", () => {
    const ended = after(lost, finish);
    expect(found(ended, settled)).toEqual([]);
    expect(found(ended, { ...settled, prints: lost.prints })).toEqual([]);
    expect(found(ended, { ...settled, prints: lost.prints }, NOW + TURN_MS + 1)).toContain(
      "field-changed state of print of clamp.gcode on Voron",
    );
  });
  it("is settled by an operator at once", () => {
    const told = after(lost, {
      do: "confirm-print",
      print: { file: "clamp.gcode", printer: "Voron" },
    });
    const stored = { ...lost, prints: settled.prints };
    expect(found(told, stored)).toEqual([]);
    expect(found(told, lost)).toEqual(["field-changed state of print of clamp.gcode on Voron"]);
  });
  it("loses one answer only", () => {
    const [line] = adoptWorkshop(waiting, lost, models, NOW)?.machines ?? [];
    expect(line).toMatchObject({ name: "Voron", line: "up" });
    const [still] = adoptWorkshop(after(idle, mute), idle, models, NOW)?.machines ?? [];
    expect(still).toMatchObject({ name: "Voron", line: "mute" });
  });
});

describe("a print that somebody wrote down", () => {
  const written = after(idle, {
    do: "record-print",
    model: "anvil",
    file: anvil,
    printer: "Voron",
    state: "completed",
  });
  it("is only in the history", () => {
    const stored = { ...idle, prints: [print(1, anvil, { state: "completed" })] };
    expect(found(written, stored)).toEqual([]);
    expect(found(written, idle)).toEqual(["missing print of anvil.gcode on Voron"]);
    expect(found(written, { ...stored, machines: [printing(anvil), machine("Prusa")] })).toContain(
      "command-extra start on Voron",
    );
  });
});

describe("what is told of a print", () => {
  const ended = (
    changes: Partial<StoredPrint>,
    seconds: number | null,
    whole = seconds,
  ): StoredWorkshop => ({
    machines: [
      machine("Voron", { runs: [{ id: "7", seconds, whole, mm: 1000 }] }),
      machine("Prusa"),
    ],
    prints: [print(1, wedge, { state: "completed", run: "7", seconds: 60, ...changes })],
  });
  it.each<{ name: string; changes: Partial<StoredPrint> }>([
    { name: "none", changes: { run: null } },
    { name: "one that the printer does not know", changes: { run: "9" } },
  ])("needs a run of the printer, and is reported with $name", ({ changes }) => {
    const stored = { ...freed, prints: [{ ...wedgeDone, ...changes }, ...freed.prints.slice(1)] };
    expect(found(after(busy, finish), stored)).toEqual([
      "field-changed run of print of wedge.gcode on Voron",
    ]);
  });
  it("needs no run if it was only uploaded", () => {
    const uploaded = {
      ...idle,
      machines: [machine("Voron", { received: orders(wedge).slice(0, 1) }), machine("Prusa")],
      prints: [print(1, wedge, { state: "completed" })],
    };
    expect(found(after(idle, send(wedge, false)), uploaded)).toEqual([]);
  });
  it("is reported if two prints are the same run", () => {
    const twin = print(4, wedge, { state: "completed", run: "1", seconds: 60 });
    const stored = { ...freed, prints: [...freed.prints, twin] };
    expect(found(known(stored), stored)).toEqual([
      "duplicated run of print of wedge.gcode on Voron",
    ]);
  });
  it.each([
    { name: "the time of printing", stored: ended({}, 62, 90) },
    { name: "the whole time", stored: ended({}, 40, 58) },
    { name: "the filament", stored: ended({ grams: 2.98 }, 60) },
  ])("is accepted if it agrees with the printer on $name", ({ stored }) => {
    expect(found(known(stored), stored)).toEqual([]);
  });
  it.each([
    { name: "a wrong duration", stored: ended({ seconds: 90 }, 60), reported: "duration" },
    { name: "a duration that is too long", stored: ended({}, 57), reported: "duration" },
    { name: "a duration that is too short", stored: ended({}, 63), reported: "duration" },
    { name: "no duration", stored: ended({ seconds: null }, 60), reported: "duration" },
    { name: "an end before the end", stored: ended({}, null), reported: "end" },
    { name: "less filament", stored: ended({ grams: 2.96 }, 60), reported: "filament" },
    { name: "more filament", stored: ended({ grams: 3 }, 60), reported: "filament" },
    { name: "no filament", stored: ended({ grams: null }, 60), reported: "filament" },
  ])("is reported with $name", ({ stored, reported }) => {
    expect(found(known(stored), stored)).toEqual([
      `field-changed ${reported} of print of wedge.gcode on Voron`,
    ]);
  });
  it.each<{ name: string; stored: StoredWorkshop; reported: string; before?: StoredWorkshop }>([
    {
      name: "another state",
      stored: { ...busy, prints: [print(1, wedge, { state: "failed" }), ...busy.prints.slice(1)] },
      reported: "field-changed state of print of wedge.gcode on Voron",
    },
    {
      name: "another printer",
      stored: {
        ...busy,
        prints: [busy.prints[0], print(2, clamp, { printer: "Prusa" }), busy.prints[2]],
      },
      reported: "field-changed printer of print of clamp.gcode on Voron",
    },
    {
      name: "another state of the printer",
      stored: { ...busy, machines: [printing(wedge, { status: "ready" }), machine("Prusa")] },
      reported: "field-changed status of Voron",
    },
    {
      name: "a drain that nobody asked for",
      stored: { ...busy, machines: [printing(wedge, { drained: true }), machine("Prusa")] },
      reported: "field-changed drain of Voron",
    },
    {
      name: "another rule for its release",
      stored: { ...busy, machines: [printing(wedge, { asks: true }), machine("Prusa")] },
      reported: "field-changed need of a release on Voron",
    },
    {
      name: "another priority",
      stored: { ...busy, prints: [busy.prints[0], print(2, clamp, { priority: "low" })] },
      reported: "field-changed priority of print of clamp.gcode on Voron",
      before: { ...busy, prints: busy.prints.slice(0, 2) },
    },
    {
      name: "another origin",
      stored: {
        ...busy,
        prints: [print(1, wedge, { state: "printing", outside: true }), ...busy.prints.slice(1)],
      },
      reported: "field-changed origin of print of wedge.gcode on Voron",
    },
    {
      name: "no printer",
      stored: { ...busy, machines: busy.machines.slice(0, 1) },
      reported: "missing printer Prusa",
    },
  ])("is reported with $name", ({ stored, reported, before = busy }) => {
    expect(found(known(before), stored)).toEqual([reported]);
  });
});

describe("a printer itself", () => {
  const control = (order: "pause" | "resume" | "cancel"): WorkshopIntent => ({
    do: "control-print",
    printer: "Voron",
    control: order,
  });
  const stopped = (...received: StoredMachine["received"]): StoredWorkshop => ({
    machines: [
      machine("Voron", { received: [...orders(wedge), ...received], runs: [wedgeRun] }),
      machine("Prusa"),
    ],
    prints: [{ ...wedgeDone, state: "cancelled" }, print(2, clamp), print(3, anvil)],
  });
  const halted = (does: "printing" | "paused", ...received: string[]): StoredWorkshop => ({
    machines: [
      printing(wedge, {
        does,
        status: does,
        received: [...orders(wedge), ...received.map((command) => ({ command, sha256: "" }))],
      }),
      machine("Prusa"),
    ],
    prints: [print(1, wedge, { state: does }), ...busy.prints.slice(1)],
  });

  it("must do what PrintStash says that it does", () => {
    const stored = { ...busy, machines: [printing(wedge, { does: "ready" }), machine("Prusa")] };
    expect(found(known(busy), stored)).toEqual(["field-changed what Voron does"]);
  });
  it("must print the bytes of the print that it is on", () => {
    const other = printing(wedge, { prints: anvil.sha256 });
    expect(found(known(busy), { ...busy, machines: [other, machine("Prusa")] })).toEqual([
      "field-changed what Voron prints",
    ]);
  });
  it("must be told to cancel", () => {
    const cancelled = after(busy, control("cancel"));
    expect(found(cancelled, stopped({ command: "cancel", sha256: "" }))).toEqual([]);
    expect(found(cancelled, stopped())).toEqual(["command-missing cancel on Voron"]);
  });
  it("must not be told to cancel twice", () => {
    const twice = [
      { command: "cancel", sha256: "" },
      { command: "cancel", sha256: "" },
    ];
    expect(found(after(busy, control("cancel")), stopped(...twice))).toEqual([
      "command-extra cancel on Voron",
    ]);
  });
  it("must be told to pause", () => {
    const paused = after(busy, control("pause"));
    expect(found(paused, halted("paused", "pause"))).toEqual([]);
    expect(found(paused, halted("paused"))).toEqual(["command-missing pause on Voron"]);
  });
  it("must be told to go on", () => {
    const resumed = after(halted("paused", "pause"), control("resume"));
    expect(found(resumed, halted("printing", "pause", "resume"))).toEqual([]);
    expect(found(resumed, halted("printing", "pause"))).toEqual([
      "command-missing resume on Voron",
    ]);
  });
});

describe("a printer that waits for its operator", () => {
  const ended = (gate: StoredPrint["gate"], drained = false): StoredWorkshop => ({
    machines: [machine("Voron", { drained, received: orders(wedge), runs: [wedgeRun] })],
    prints: [{ ...wedgeDone, gate }, print(2, clamp)],
  });
  const decide = (decision: "release" | "hold"): WorkshopIntent => ({
    do: "decide-print",
    print: { file: "wedge.gcode", printer: "Voron" },
    decision,
  });
  const taken: StoredWorkshop = {
    machines: [
      printing(clamp, { received: [...orders(wedge), ...orders(clamp)], runs: [wedgeRun] }),
    ],
    prints: [{ ...wedgeDone, gate: "released" }, print(2, clamp, { state: "printing" })],
  };

  it("goes on once it is released", () => {
    const released = after(ended("pending"), decide("release"));
    expect(found(released, ended("released"))).toEqual([]);
    expect(found(released, taken)).toEqual([]);
    expect(found(released, ended("pending"))).toEqual([
      "field-changed release of print of wedge.gcode on Voron",
    ]);
  });
  it("takes nothing more once it is held", () => {
    const held = after(ended("pending"), decide("hold"));
    expect(found(held, ended("held", true))).toEqual([]);
    expect(found(held, ended("held"))).toEqual(["field-changed drain of Voron"]);
    expect(found(held, taken)).toContain("command-extra start on Voron");
  });
  it("asks for a release after each print of its own", () => {
    const asking: StoredWorkshop = {
      machines: [printing(wedge, { asks: true })],
      prints: [print(1, wedge, { state: "printing" })],
    };
    const done = (gate: StoredPrint["gate"]): StoredWorkshop => ({
      machines: [machine("Voron", { asks: true, received: orders(wedge), runs: [wedgeRun] })],
      prints: [{ ...wedgeDone, gate }],
    });
    expect(found(after(asking, finish), done("pending"))).toEqual([]);
    expect(found(after(asking, finish), done("none"))).toEqual([
      "field-changed release of print of wedge.gcode on Voron",
    ]);
  });
});

describe("the file that a print is of", () => {
  const holding = (name: string, file: number): Model => ({
    ...modelOf(anvil),
    name,
    kept: { source: "", marks: [{ ...mark(anvil), file }], trashedFiles: [] },
  });
  const held = [holding("anvil", 3), holding("twin", 4)];
  const of = (fileId: number): StoredWorkshop => ({
    ...idle,
    prints: [print(7, anvil, { fileId })],
  });

  it("is the one in the Model where its user chose it", () => {
    const workshop = after(idle, queue(anvil));
    expect(found(workshop, of(3), NOW, held)).toEqual([]);
    expect(found(workshop, of(4), NOW, held)).toEqual([
      "field-changed file of print of anvil.gcode on Voron",
    ]);
  });
  it("is in a Model", () => {
    const start: WorkshopIntent = { do: "start-file", file: anvil, printer: "Voron" };
    const began = (fileId: number): StoredWorkshop => ({
      machines: [printing(anvil, { received: orders(anvil).slice(1) }), machine("Prusa")],
      prints: [print(7, anvil, { fileId, state: "printing" })],
    });
    const nowhere = ["field-changed file of print of anvil.gcode on Voron"];
    expect(found(after(idle, queue(anvil)), of(9), NOW, held)).toEqual(nowhere);
    expect(found(after(idle, start), began(9), NOW, held)).toEqual(nowhere);
    expect(found(after(idle, start), began(3), NOW, held)).toEqual([]);
    expect(found(after(idle, start), began(9), NOW, [])).toEqual([]);
  });
  it("may be found later if somebody began the print at the printer", () => {
    const begin: WorkshopIntent = { do: "happen", printer: "Voron", what: "start", file: anvil };
    const began = (fileId: number): StoredWorkshop => ({
      machines: [printing(anvil, { received: [] }), machine("Prusa")],
      prints: [print(7, anvil, { fileId, state: "printing", outside: true })],
    });
    expect(found(after(idle, begin), began(9), NOW, held)).toEqual([]);
    expect(found(known(began(9)), began(3), NOW, held)).toEqual([]);
    expect(found(known(began(3)), began(9), NOW, held)).toHaveLength(1);
  });
  it("stays the same", () => {
    expect(found(known(of(3)), of(4), NOW, held)).toEqual([
      "field-changed file of print of anvil.gcode on Voron",
    ]);
  });
});

describe("a world with a workshop", () => {
  const world = (workshop: Workshop): World => ({
    models,
    trash: [],
    purged: [],
    collections: [],
    trashedCollections: [],
    orders: [],
    about: [],
    views: [],
    workshop,
  });
  const states = (intent: Intent) =>
    results(world(known(busy)), intent).map(({ workshop }) =>
      workshop?.prints.map(({ state }: Print) => state),
    );
  it("changes with what happens at a printer", () => {
    expect(states(finish)).toEqual([["completed", "queued", "queued"]]);
  });
  it("keeps its prints when the Library changes", () => {
    expect(states({ do: "edit", models: ["wedge"], set: { favorite: true } })).toEqual([
      ["printing", "queued", "queued"],
    ]);
  });
});
