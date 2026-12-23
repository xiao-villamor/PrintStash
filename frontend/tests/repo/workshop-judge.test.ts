/**
 * The observer's judgement of printers and prints. A print that nobody asked for, that is made
 * twice or that is made of other bytes costs material and may hurt a machine, so each of these
 * must be reported, and a healthy queue that takes its time must not.
 */
import { describe, expect, it } from "vitest";
import { artifact } from "../e2e-real/explorer/files";
import { given } from "../e2e-real/explorer/printing/stock";
import {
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
  machines: [machine("Voron", { received: orders(wedge) }), machine("Prusa")],
  prints: [print(1, wedge, { state: "completed" }), print(2, clamp), print(3, anvil)],
};
const next: StoredWorkshop = {
  machines: [printing(clamp, { received: [...orders(wedge), ...orders(clamp)] }), machine("Prusa")],
  prints: [
    print(1, wedge, { state: "completed" }),
    print(2, clamp, { state: "printing" }),
    print(3, anvil),
  ],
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
    machines: [printing(wedge), machine("Prusa", { received: orders(anvil), ...prusa })],
    prints: [
      print(1, wedge, { state: "printing" }),
      print(2, anvil, { printer: "Prusa", state: "completed", gate: "pending" }),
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
  it.each([
    { name: "asks nothing of it", received: orders(wedge), prints: busy.prints },
    { name: "is told no", received: orders(wedge), prints: [...busy.prints, failed] },
    {
      name: "tells no itself",
      received: [...orders(wedge), refusal],
      prints: [...busy.prints, failed],
    },
  ])("may refuse another start, and PrintStash $name", ({ received, prints }) => {
    const stored = { machines: [printing(wedge, { received }), machine("Prusa")], prints };
    const ends = worked(known(busy), begin, NOW).map((workshop) => found(workshop, stored));
    expect(ends).toContainEqual([]);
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

describe("a start whose answer is lost", () => {
  const mute: WorkshopIntent = { do: "connect", printer: "Voron", line: "mute" };
  const lost: StoredWorkshop = {
    machines: [printing(clamp), machine("Prusa")],
    prints: [print(2, clamp, { state: "unknown" }), print(3, anvil)],
  };
  const waiting = after(idle, mute, queue(clamp), queue(anvil));
  const settled: StoredWorkshop = {
    machines: [machine("Voron", { received: orders(clamp) }), machine("Prusa")],
    prints: [print(2, clamp, { state: "completed" }), print(3, anvil)],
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
  it("is in the history and nowhere else", () => {
    const stored = { ...idle, prints: [print(1, anvil, { state: "completed" })] };
    expect(found(written, stored)).toEqual([]);
    expect(found(written, idle)).toEqual(["missing print of anvil.gcode on Voron"]);
    expect(found(written, { ...stored, machines: [printing(anvil), machine("Prusa")] })).toContain(
      "command-extra start on Voron",
    );
  });
});

describe("what is told of a print", () => {
  const ended = (changes: Partial<StoredPrint>, seconds: number | null): StoredWorkshop => ({
    machines: [machine("Voron", { runs: [{ id: "7", seconds }] }), machine("Prusa")],
    prints: [print(1, wedge, { state: "completed", run: "7", seconds: 60, ...changes })],
  });
  it("is accepted if it agrees with the printer", () => {
    expect(found(known(ended({}, 61)), ended({}, 61))).toEqual([]);
  });
  it.each([
    { name: "a wrong duration", stored: ended({ seconds: 90 }, 60), reported: "duration" },
    { name: "no duration", stored: ended({ seconds: null }, 60), reported: "duration" },
    { name: "an end before the end", stored: ended({}, null), reported: "end" },
  ])("is reported with $name", ({ stored, reported }) => {
    expect(found(known(stored), stored)).toEqual([
      `field-changed ${reported} of print of wedge.gcode on Voron`,
    ]);
  });
  it.each<{ name: string; stored: StoredWorkshop; reported: string }>([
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
      name: "no printer",
      stored: { ...busy, machines: busy.machines.slice(0, 1) },
      reported: "missing printer Prusa",
    },
  ])("is reported with $name", ({ stored, reported }) => {
    expect(found(known(busy), stored)).toEqual([reported]);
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
