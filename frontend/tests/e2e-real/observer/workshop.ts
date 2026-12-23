import type { Artifact } from "./world.ts";

/**
 * A print is `unknown` if the answer to its start was lost. Its printer may be printing it, so it
 * must take nothing else until somebody says what happened, or its own history does.
 */
export type PrintState =
  | "queued"
  | "unknown"
  | "printing"
  | "paused"
  | "completed"
  | "failed"
  | "cancelled";
/** Whether an operator must release the printer after a print. */
export type Gate = "none" | "pending" | "held" | "released";
export type Priority = "rush" | "normal" | "low";

/**
 * A print that PrintStash knows. `outside` is one that somebody started at the printer itself.
 * `fileId` is the file in the Library that it is a print of. Until that is known, `model` is
 * where its user found the file, if that was in a Model.
 *
 * `due` is when a queued print must have started at the latest, once nothing is in its way.
 * `known` is the state that PrintStash saw last, while the printer went on out of its reach.
 * `anywhere` says that its place in the queue is not decided, and `canRetry` that the product
 * offers to print it again. It is `counted` once what its result changes elsewhere was seen,
 * and `said` to have ended if that is only the word of an operator. It `began` if the printer has
 * a run of it, which one that was refused or only uploaded has not.
 */
export type Print = {
  id: number | null;
  file: Artifact;
  fileId: number | null;
  model: string | null;
  printer: string;
  state: PrintState;
  known: PrintState | null;
  priority: Priority;
  gate: Gate;
  outside: boolean;
  due: number | null;
  anywhere: boolean;
  canRetry: boolean;
  counted: boolean;
  said: boolean;
  began: boolean;
};

/** What a printer was told, and the bytes of the file at that moment. */
export type Receipt = { command: string; sha256: string };

export type Line = "up" | "slow" | "mute" | "down";

/**
 * A printer. `does` is what it does in truth, whatever PrintStash can see of it. `asks` says
 * that it waits for an operator after each print, and `drained` that it takes nothing from the
 * queue. A `mute` line loses the answer to the next start.
 * `behind` is until when PrintStash may not have noticed a change of the `line`.
 */
export type Machine = {
  name: string;
  does: "ready" | "printing" | "paused" | "error";
  asks: boolean;
  drained: boolean;
  line: Line;
  behind: number | null;
  received: Receipt[];
};

/** The printers, and their prints. Those that wait are in the order of the queue. */
export type Workshop = { machines: Machine[]; prints: Print[] };

/** A print by what the user sees of it: the first in the list with that file and printer. */
export type PrintRef = { file: string; printer: string };

/** What somebody does at the screen of a printer. */
export type Happening = "finish" | "fail" | "pause" | "resume" | "cancel" | "start" | "clear";

type Chosen = { model: string; file: Artifact; printer: string };

/**
 * What the user asked of the printers, or what happened to one. `set-up` is what somebody
 * prepared before, whatever was known.
 */
export type WorkshopIntent =
  | { do: "set-up"; workshop: Workshop }
  | ({ do: "queue-print"; copies: number; priority: Priority } & Chosen)
  | ({ do: "record-print"; state: "completed" | "failed" } & Chosen)
  | ({ do: "send-print"; start: boolean } & Chosen)
  | { do: "start-file"; file: Artifact; printer: string }
  | { do: "delete-file"; file: Artifact; printer: string }
  | { do: "control-print"; printer: string; control: "pause" | "resume" | "cancel" }
  | { do: "remove-print"; print: PrintRef }
  | { do: "move-print"; print: PrintRef; up: boolean }
  | { do: "edit-print"; print: PrintRef; set: { printer?: string; priority?: Priority } }
  | { do: "retry-print"; print: PrintRef }
  | { do: "confirm-print"; print: PrintRef }
  | { do: "decide-print"; print: PrintRef; decision: "release" | "hold" }
  | { do: "drain-printer"; printer: string; on: boolean }
  | { do: "happen"; printer: string; what: Happening; file: Artifact | null }
  | { do: "connect"; printer: string; line: Line }
  | { do: "await-printer"; printer: string };

const NAMES = new Set<string>([
  "set-up",
  "queue-print",
  "record-print",
  "send-print",
  "start-file",
  "delete-file",
  "control-print",
  "remove-print",
  "move-print",
  "edit-print",
  "retry-print",
  "confirm-print",
  "decide-print",
  "drain-printer",
  "happen",
  "connect",
  "await-printer",
] satisfies WorkshopIntent["do"][]);

const SHORT = 12;

/** The start of a digest, which is all that the name of a file on a printer holds of it. */
export const short = (sha256: string) => sha256.slice(0, SHORT);
export const alike = (a: string, b: string) => short(a) === short(b);

export const isAboutPrinting = (intent: { do: string }): intent is WorkshopIntent =>
  NAMES.has(intent.do);

/** How long PrintStash may take to start what waits, and to find a printer again. */
export const TURN_MS = 50_000;

/** What the workshop does not allow, because the print or the printer is not like that. */
export class NotLikeThat extends Error {}

const RANK = { rush: 0, normal: 1, low: 2 } satisfies Record<Priority, number>;
export const ENDED: ReadonlySet<PrintState> = new Set(["completed", "failed", "cancelled"]);

/** Whether a print or a printer is in the middle of printing, paused or not. */
export const isPrinting = (state: PrintState | Machine["does"]): boolean =>
  state === "printing" || state === "paused";

export function machineOf({ machines }: Workshop, printer: string): Machine {
  const found = machines.find(({ name }) => name === printer);
  if (!found) throw new NotLikeThat(`No printer ${printer}`);
  return found;
}

/** What waits, in the order in which it is printed. */
export const queueOf = ({ prints }: Workshop): Print[] =>
  prints
    .filter(({ state }) => state === "queued")
    .toSorted((a, b) => RANK[a.priority] - RANK[b.priority]);

/** The print that a printer is busy with, as far as it was not started elsewhere. */
export const runningOn = ({ prints }: Workshop, printer: string): Print | undefined =>
  prints.find((print) => print.printer === printer && isPrinting(print.state));

const unknownOn = ({ prints }: Workshop, printer: string): Print | undefined =>
  prints.find((print) => print.printer === printer && print.state === "unknown");

/** Whether a printer would take the next print of the queue now. */
export function isFree(workshop: Workshop, { name, does, drained, line, behind }: Machine) {
  const waits = workshop.prints.some(
    ({ printer, gate, state }) => printer === name && (gate === "pending" || state === "unknown"),
  );
  return does === "ready" && !drained && line !== "down" && behind === null && !waits;
}

/** The queued print whose turn it is at a printer, or is `already` if PrintStash is quick. */
export function nextOn(workshop: Workshop, printer: string, already = false): Print | undefined {
  const machine = machineOf(workshop, printer);
  if (!isFree(workshop, already ? { ...machine, behind: null } : machine)) return undefined;
  return queueOf(workshop).find((print) => print.printer === printer);
}

/**
 * The queued prints that a printer may take now. It is one, unless some have no decided place:
 * each of those may also come first among the prints of the same priority.
 */
export function turnsOn(workshop: Workshop, printer: string): Print[] {
  const next = nextOn(workshop, printer, true);
  if (!next) return [];
  const lane = queueOf(workshop).filter(
    (print) => print.printer === printer && print.priority === next.priority,
  );
  const settled = lane.find(({ anywhere }) => !anywhere);
  return lane.filter((print) => print.anywhere || print === settled);
}

/** Whether nothing is about to change at a printer, so that a step can count on it. */
export function isCalm(workshop: Workshop, printer: string): boolean {
  const { line, behind } = machineOf(workshop, printer);
  return line !== "down" && behind === null && !nextOn(workshop, printer);
}

const replace = <T>(list: T[], old: T, ...by: T[]): T[] =>
  list.flatMap((one) => (one === old ? by : [one]));

const withMachine = (workshop: Workshop, printer: string, change: Partial<Machine>): Workshop => {
  const machine = machineOf(workshop, printer);
  return { ...workshop, machines: replace(workshop.machines, machine, { ...machine, ...change }) };
};

export const withPrint = (workshop: Workshop, print: Print, change: Partial<Print>): Workshop => ({
  ...workshop,
  prints: replace(workshop.prints, print, { ...print, ...change }),
});

const told = (workshop: Workshop, printer: string, ...receipts: Receipt[]): Workshop =>
  withMachine(workshop, printer, {
    received: [...machineOf(workshop, printer).received, ...receipts],
  });

const printOf = (file: Artifact, printer: string, more: Partial<Print> = {}): Print => ({
  id: null,
  file,
  fileId: null,
  model: null,
  printer,
  state: "queued",
  known: null,
  priority: "normal",
  gate: "none",
  outside: false,
  due: null,
  anywhere: false,
  canRetry: false,
  counted: false,
  said: false,
  began: false,
  ...more,
});

const added = (workshop: Workshop, ...prints: Print[]): Workshop => ({
  ...workshop,
  prints: [...workshop.prints, ...prints],
});

const upload = ({ sha256 }: Artifact): Receipt => ({ command: "upload", sha256 });

function begun(workshop: Workshop, print: Print): Workshop {
  const { line } = machineOf(workshop, print.printer);
  const state = line === "mute" ? "unknown" : "printing";
  return withMachine(
    told(
      withPrint(workshop, print, { state, due: null, anywhere: false, began: true }),
      print.printer,
      {
        command: "start",
        sha256: print.file.sha256,
      },
    ),
    print.printer,
    { does: "printing", line: line === "mute" ? "up" : line },
  );
}

/** A queued print is sent to its printer and begins. */
export const started = (workshop: Workshop, print: Print): Workshop =>
  begun(told(workshop, print.printer, upload(print.file)), print);

function found({ prints }: Workshop, { file, printer }: PrintRef, state: PrintState): Print {
  const one = prints.find(
    (print) =>
      print.file.name === file &&
      print.printer === printer &&
      print.state === state &&
      (state !== "failed" || print.canRetry),
  );
  if (!one) throw new NotLikeThat(`No ${state} print of ${file} on ${printer}`);
  return one;
}

const reachable = (workshop: Workshop, printer: string) =>
  machineOf(workshop, printer).line !== "down";

function toldToPrint(workshop: Workshop, print: Print): Workshop[] {
  const { file, printer } = print;
  if (!isPrinting(machineOf(workshop, printer).does)) return [begun(added(workshop, print), print)];
  const failed: Print = { ...print, state: "failed" };
  const refused = told(workshop, printer, { command: "refused start", sha256: file.sha256 });
  return [workshop, added(refused, failed), added(workshop, failed)];
}

function sent(
  workshop: Workshop,
  { model, file: { name, sha256 }, printer, start }: Extract<WorkshopIntent, { do: "send-print" }>,
): Workshop[] {
  const print = printOf({ name, sha256 }, printer, { model });
  if (!reachable(workshop, printer))
    return [added(workshop, { ...print, state: "failed" }), workshop];
  const busy = runningOn(workshop, printer) ?? unknownOn(workshop, printer);
  const { does } = machineOf(workshop, printer);
  if (busy && isPrinting(does) && alike(busy.file.sha256, sha256)) {
    const refused = told(workshop, printer, { command: "refused upload", sha256 });
    const failed: Print = { ...print, state: "failed" };
    return [workshop, refused, added(refused, failed), added(workshop, failed)];
  }
  const uploaded = told(workshop, printer, upload(print.file));
  if (!start) return [added(uploaded, { ...print, state: "completed", counted: true })];
  return [...(isPrinting(does) ? [workshop] : []), ...toldToPrint(uploaded, print)];
}

/** Whether a printer is asked for something that it may not take. */
export const mayBeInVain = (intent: { do: string }): boolean =>
  intent.do === "send-print" || intent.do === "start-file";

/**
 * Whether a printer was asked for something and took nothing, not even as a print that failed.
 * Only the user of PrintStash can be told of that.
 */
export const isInVain = (intent: { do: string }, before: Workshop, after: Workshop): boolean =>
  mayBeInVain(intent) && before.prints === after.prints;

const ENDS = { finish: "completed", fail: "failed", cancel: "cancelled" } as const;

function ended(workshop: Workshop, printer: string, state: PrintState, now: number): Workshop {
  const machine = machineOf(workshop, printer);
  const lost = unknownOn(workshop, printer);
  const print = runningOn(workshop, printer) ?? lost;
  const does = state === "failed" ? "error" : "ready";
  const behind = print && print === lost ? now + TURN_MS : machine.behind;
  const after = withMachine(workshop, printer, { does, behind });
  if (!print) return after;
  const gate = machine.asks && !print.outside ? "pending" : "none";
  const isUnseen = machine.line === "down" || print === lost;
  const known = isUnseen ? (print.known ?? print.state) : null;
  return withPrint(after, print, { state, gate, known, counted: print === lost });
}

function turned(workshop: Workshop, printer: string, state: "printing" | "paused"): Workshop {
  const { does, line } = machineOf(workshop, printer);
  if (does !== (state === "paused" ? "printing" : "paused"))
    throw new NotLikeThat(`${printer} is ${does}`);
  const after = withMachine(workshop, printer, { does: state });
  const print = runningOn(workshop, printer);
  if (!print) return after;
  const known = line === "down" ? (print.known ?? print.state) : null;
  return withPrint(after, print, { state, known });
}

function happened(
  workshop: Workshop,
  { printer, what, file }: Extract<WorkshopIntent, { do: "happen" }>,
  now: number,
): Workshop {
  const { does } = machineOf(workshop, printer);
  if (what === "pause") return turned(workshop, printer, "paused");
  if (what === "resume") return turned(workshop, printer, "printing");
  if (what === "clear") return withMachine(workshop, printer, { does: "ready" });
  if (what !== "start") {
    if (!isPrinting(does)) throw new NotLikeThat(`${printer} is ${does}`);
    return ended(workshop, printer, ENDS[what], now);
  }
  if (!file) throw new NotLikeThat("Nothing to start");
  const running = printOf(file, printer, { state: "printing", outside: true, began: true });
  return withMachine(added(workshop, running), printer, { does: "printing" });
}

function controlled(
  workshop: Workshop,
  { printer, control }: Extract<WorkshopIntent, { do: "control-print" }>,
  now: number,
): Workshop {
  const ordered = told(workshop, printer, { command: control, sha256: "" });
  if (control === "cancel") return ended(ordered, printer, "cancelled", now);
  return turned(ordered, printer, control === "pause" ? "paused" : "printing");
}

function moved(workshop: Workshop, print: Print, up: boolean): Workshop {
  const lane = queueOf(workshop).filter(({ priority }) => priority === print.priority);
  const other = lane[lane.indexOf(print) + (up ? -1 : 1)];
  if (!other) throw new NotLikeThat("Nothing to change places with");
  const prints = workshop.prints.map((one) =>
    one === print ? other : one === other ? print : one,
  );
  return { ...workshop, prints };
}

function decided(
  workshop: Workshop,
  { print: { file, printer }, decision }: Extract<WorkshopIntent, { do: "decide-print" }>,
): Workshop {
  const print = workshop.prints.find(
    (one) => one.gate === "pending" && one.file.name === file && one.printer === printer,
  );
  if (!print) throw new NotLikeThat(`Nothing to release on ${printer}`);
  const gate = decision === "release" ? "released" : "held";
  const after = withPrint(workshop, print, { gate });
  return decision === "release" ? after : withMachine(after, printer, { drained: true });
}

/**
 * Every workshop that an intent can leave, if the product carries it out in full.
 *
 * What waits is not started here, because the queue has its own time: see `caughtUp`.
 */
export function worked(workshop: Workshop, intent: WorkshopIntent, now: number): Workshop[] {
  switch (intent.do) {
    case "set-up":
      return [intent.workshop];
    case "queue-print": {
      const { model, file, printer, copies, priority } = intent;
      machineOf(workshop, printer);
      return [
        added(
          workshop,
          ...Array.from({ length: copies }, () => printOf(file, printer, { model, priority })),
        ),
      ];
    }
    case "record-print": {
      const { model, file, printer, state } = intent;
      return [added(workshop, printOf(file, printer, { model, state, counted: true }))];
    }
    case "send-print":
      return sent(workshop, intent);
    case "start-file":
      return toldToPrint(workshop, printOf(intent.file, intent.printer));
    case "delete-file":
      return [told(workshop, intent.printer, { command: "delete", sha256: intent.file.sha256 })];
    case "control-print":
      return [controlled(workshop, intent, now)];
    case "remove-print": {
      const print = found(workshop, intent.print, "queued");
      return [{ ...workshop, prints: replace(workshop.prints, print) }];
    }
    case "move-print":
      return [moved(workshop, found(workshop, intent.print, "queued"), intent.up)];
    case "edit-print": {
      const print = found(workshop, intent.print, "queued");
      const { priority } = intent.set;
      if (priority === undefined || priority === print.priority)
        return [withPrint(workshop, print, { ...intent.set, due: null })];
      const last = { ...print, ...intent.set, due: null };
      return [added({ ...workshop, prints: replace(workshop.prints, print) }, last)];
    }
    case "retry-print": {
      const print = found(workshop, intent.print, "failed");
      return [
        withPrint(workshop, print, { state: "queued", gate: "none", known: null, anywhere: true }),
      ];
    }
    case "confirm-print": {
      const print = found(workshop, intent.print, "unknown");
      const gate = machineOf(workshop, print.printer).asks ? "pending" : "none";
      return [withPrint(workshop, print, { state: "completed", gate, counted: true, said: true })];
    }
    case "decide-print":
      return [decided(workshop, intent)];
    case "drain-printer":
      return [withMachine(workshop, intent.printer, { drained: intent.on })];
    case "happen":
      return [happened(workshop, intent, now)];
    case "connect": {
      const { line, behind } = machineOf(workshop, intent.printer);
      const isOther = (line === "down") !== (intent.line === "down");
      const until = isOther ? now + TURN_MS : behind;
      return [withMachine(workshop, intent.printer, { line: intent.line, behind: until })];
    }
    case "await-printer": {
      const next = nextOn(workshop, intent.printer);
      const waited = next ? withPrint(workshop, next, { due: now }) : workshop;
      const { behind } = machineOf(workshop, intent.printer);
      return [withMachine(waited, intent.printer, { behind: behind === null ? null : now })];
    }
  }
}
