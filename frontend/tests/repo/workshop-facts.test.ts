/**
 * What the observer reads off the pages about printers decides whether a user was told the truth
 * about a print, so a page that shows another printer, state or order must read as another one.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { artifact } from "../e2e-real/explorer/files";
import { compareShown, type Fact, type Stored } from "../e2e-real/observer/judge";
import { factsOf } from "../e2e-real/observer/page-facts";
import type { StoredPrint } from "../e2e-real/observer/workshop-judge";

const print = (id: number, name: string, changes: Partial<StoredPrint> = {}): StoredPrint => ({
  id,
  file: artifact(name),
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
const machine = (id: number, name: string, status: string) => ({
  id,
  name,
  status,
  drained: false,
  asks: false,
  does: "ready" as const,
  prints: null,
  received: [],
  runs: [],
});
const stored: Stored = {
  models: [],
  trash: [],
  collections: [],
  trashedCollections: [],
  workshop: {
    machines: [machine(1, "Voron", "printing"), machine(2, "Prusa", "ready")],
    prints: [
      print(2, "clamp.gcode"),
      print(3, "anvil.gcode"),
      print(1, "wedge.gcode", { state: "printing" }),
    ],
  },
};

const row = (file: string, printer: string, state: string) => `    - strong: ${file}
    - text: Position 1 · normal
    - strong: ${printer}
    - text: manual
    - strong: ${state}
    - button "Edit ${file}"
`;
const queue = (view: string, ...rows: string[]) => `- main:
  - heading "Printers" [level=1]
  - button "2 Queued"
  - button "1 Active"
  - region "${view} print jobs":
${rows.join("")}`;
const fleet = (voron: string, prusa: string) => `- main:
  - heading "Printers" [level=1]
  - region "Fleet summary":
    - button "1 Active jobs"
    - button "2 Queued jobs"
  - article:
    - heading "Voron" [level=2]:
      - link "Voron"
    - paragraph: Moonraker
    - text: ${voron} Current job
  - article:
    - heading "Prusa" [level=2]:
      - link "Prusa"
    - paragraph: Moonraker
    - text: ${prusa} Current job
`;
const work = (state: string, file: string) => `  - region "Current job":
    - heading "Current job" [level=2]
    - text: ${state}
    - paragraph: ${file}
    - paragraph: ${file}__vault-f1-26351de84e53.gcode
    - paragraph: "Up next: anvil__vault-f3-42d90377814d.gcode"
`;
const history = (...rows: [string, string][]) => `  - table "Print history":
    - rowgroup:
${rows
  .map(
    ([file, outcome]) => `      - row "a run":
        - 'cell "a print Run #1 · ${file}"':
          - heading "a print" [level=3]:
            - button "a print"
          - paragraph: "Run #1 · ${file}"
        - cell "${outcome} no print start recorded"
        - cell "Not recorded"
`,
  )
  .join("")}`;
const page = (status: string, ...parts: string[]) => `- main:
  - heading "Voron" [level=1]
  - paragraph: ${status} Moonraker · Live
${parts.join("")}`;

const read = (address: string, snapshot: string) => factsOf(address, snapshot);
const shown = (address: string, snapshot: string) =>
  read(address, snapshot).facts.map(({ name, values }: Fact) => [name, values]);
const wrong = (address: string, snapshot: string) =>
  compareShown(read(address, snapshot), stored).map(({ subject }) => subject);

describe("a printer out of reach", () => {
  const idle = work("Offline", "wedge");
  it.each([
    { name: "beside its name", snapshot: page("offline"), away: true },
    { name: "with its current job", snapshot: page("ready", idle), away: true },
    { name: "nowhere", snapshot: page("ready", work("Live", "wedge")), away: false },
  ])("is told $name", ({ snapshot, away }) => {
    expect(read("/printers/1", snapshot).away).toBe(away);
  });
});

const QUEUE = "/printers?tab=queue";
const queued = queue(
  "Queued",
  row("clamp.gcode", "Voron", "queued"),
  row("anvil.gcode", "Voron", "queued"),
);

describe("the pages about printers", () => {
  it.each([
    { name: "the queue", address: QUEUE, snapshot: queued },
    {
      name: "what is active",
      address: QUEUE,
      snapshot: queue("Active", row("wedge.gcode", "Voron", "printing")),
    },
    { name: "the fleet", address: "/printers", snapshot: fleet("printing", "ready") },
    {
      name: "a printer",
      address: "/printers/1",
      snapshot: page("printing", work("printing", "wedge")),
    },
    {
      name: "the runs of a printer",
      address: "/printers/1?tab=jobs",
      snapshot: page(
        "printing",
        history(["anvil.gcode", "Queued"], ["clamp.gcode", "Queued"], ["wedge.gcode", "Printing"]),
      ),
    },
  ])("read right on $name", ({ address, snapshot }) => {
    expect(read(address, snapshot).absent).toEqual([]);
    expect(shown(address, snapshot).length).toBeGreaterThan(0);
    expect(wrong(address, snapshot)).toEqual([]);
  });
  it.each([
    {
      name: "another printer",
      address: QUEUE,
      snapshot: queued.replace("strong: Voron", "strong: Prusa"),
      fact: "queued prints",
    },
    {
      name: "a print too few",
      address: QUEUE,
      snapshot: queue("Queued", row("clamp.gcode", "Voron", "queued")),
      fact: "queued prints",
    },
    {
      name: "another order",
      address: QUEUE,
      snapshot: queue(
        "Queued",
        row("anvil.gcode", "Voron", "queued"),
        row("clamp.gcode", "Voron", "queued"),
      ),
      fact: "order of the queue",
    },
    {
      name: "another number",
      address: QUEUE,
      snapshot: queued.replace("2 Queued", "3 Queued"),
      fact: "number of queued prints",
    },
    {
      name: "another state of a printer",
      address: "/printers",
      snapshot: fleet("ready", "ready"),
      fact: "printers",
    },
    {
      name: "another state on the page of a printer",
      address: "/printers/1",
      snapshot: page("paused", work("printing", "wedge")),
      fact: "status of the printer",
    },
    {
      name: "another print",
      address: "/printers/1",
      snapshot: page("printing", work("printing", "clamp")),
      fact: "current print",
    },
    {
      name: "another outcome",
      address: "/printers/1?tab=jobs",
      snapshot: page(
        "printing",
        history(["anvil.gcode", "Queued"], ["clamp.gcode", "Queued"], ["wedge.gcode", "Failed"]),
      ),
      fact: "runs of the printer",
    },
  ])("read wrong with $name", ({ address, snapshot, fact }) => {
    expect(wrong(address, snapshot)).toContain(`${fact} at ${address}`);
  });
  it("read the copies of a print as the same file", () => {
    const copies = queue("Queued", row("clamp.gcode · copy 1", "Voron", "queued"));
    expect(shown(QUEUE, copies)).toContainEqual(["order of the queue", ["clamp.gcode"]]);
  });
  it("read a run that somebody wrote down by its title", () => {
    const written = history(["wedge.gcode", "Completed"])
      .replaceAll("a print", "wedge.gcode")
      .replaceAll(" · wedge.gcode", "");
    expect(shown("/printers/1?tab=jobs", page("ready", written))).toContainEqual([
      "runs of the printer",
      ["wedge.gcode: completed"],
    ]);
  });
  it("say nothing of a list that a user has filtered", () => {
    const filter = `  - combobox "Printer":
    - option "All printers"
    - option "Prusa" [selected]
`;
    const names = shown(QUEUE, queue("Queued") + filter).map(([name]) => name);
    expect(names).toEqual(["number of queued prints", "number of active prints"]);
  });
  it("say nothing of a print while the connection is made", () => {
    const connecting = page("printing", work("Reconnecting…", "wedge"));
    expect(shown("/printers/1", connecting).map(([name]) => name)).toEqual([
      "status of the printer",
    ]);
  });
  it("are incomplete without their printers", () => {
    expect(read("/printers", "- main").absent).toEqual(["printers"]);
    expect(read("/printers/1", "- main").absent).toEqual(["status of the printer"]);
  });
});
