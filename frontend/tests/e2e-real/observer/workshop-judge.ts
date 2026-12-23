import type { Discrepancy } from "./judge.ts";
import {
  alike,
  ENDED,
  isPrinting,
  machineOf,
  nextOn,
  queueOf,
  short,
  started,
  TURN_MS,
  turnsOn,
  withPrint,
  type Gate,
  type Machine,
  type Print,
  type PrintState,
  type Priority,
  type Receipt,
  type Workshop,
} from "./workshop.ts";
import type { Artifact, Model } from "./world.ts";

/**
 * A print in the public API. `run` is what the printer calls it, once it said so. `fileId` tells
 * the file of a print that somebody only wrote down, which no printer has a name for. `grams` is
 * the filament that it took, where that was read.
 */
export type StoredPrint = {
  id: number;
  file: Artifact;
  fileId: number;
  printer: string;
  state: PrintState;
  gate: Gate;
  priority: Priority;
  outside: boolean;
  canRetry: boolean;
  seconds: number | null;
  grams?: number | null;
  run: string | null;
};

/**
 * A run in the history of the printer itself. `seconds` is the time in which it printed, and
 * `whole` the time from its start to its end. PrintStash keeps the whole time of a print that it
 * watched, and the time of printing of one that it only read about, so both are accepted. `mm` is
 * the length of the filament that it took.
 */
export type Run = { id: string; seconds: number | null; whole: number | null; mm: number };

/**
 * A printer in the public API, and what is seen at the machine itself: what it `does`, the
 * bytes that it prints, what it was told since the installation began, and its own history.
 */
export type StoredMachine = {
  id: number;
  name: string;
  status: string;
  drained: boolean;
  asks: boolean;
  does: Machine["does"];
  prints: string | null;
  received: Receipt[];
  runs: Run[];
};

/** Printers and prints as an outsider sees them. Those that wait are in the order of the queue. */
export type StoredWorkshop = { machines: StoredMachine[]; prints: StoredPrint[] };

function without<T>(from: T[], taken: T[], same: (a: T, b: T) => boolean): T[] {
  const left = [...taken];
  return from.filter((one) => {
    const at = left.findIndex((other) => same(one, other));
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}

type Pair = { print: Print; found: StoredPrint };

function pairPrints(prints: Print[], stored: StoredPrint[]) {
  const pairs: Pair[] = [];
  let lost = prints;
  let extra = stored;
  const match = (same: (print: Print, found: StoredPrint) => boolean) => {
    for (const print of lost) {
      const found = extra.find((one) => same(print, one));
      if (!found) continue;
      pairs.push({ print, found });
      lost = lost.filter((one) => one !== print);
      extra = extra.filter((one) => one !== found);
    }
  };
  const isNew = ({ id }: Print) => id === null;
  const sameFile = (print: Print, found: StoredPrint) =>
    alike(print.file.sha256, found.file.sha256) && print.printer === found.printer;
  match(({ id }, found) => id === found.id);
  match((print, found) => isNew(print) && sameFile(print, found) && print.state === found.state);
  match((print, found) => isNew(print) && sameFile(print, found));
  return { pairs, lost, extra };
}

const isAlike = (a: Print, b: Print) =>
  a.state === b.state &&
  a.printer === b.printer &&
  a.priority === b.priority &&
  alike(a.file.sha256, b.file.sha256);

/**
 * The workshop with every print begun that the product has begun and was allowed to.
 *
 * A print that waits may start at any time once its printer is free, so whether it has is read
 * from what is stored. One whose file was deleted meanwhile must fail and not be printed.
 */
export function caughtUp(workshop: Workshop, stored: StoredWorkshop, models: Model[]): Workshop {
  let after = workshop;
  const isHeld = ({ file }: Print) =>
    models.some(({ files }) => files.some(({ sha256 }) => alike(sha256, file.sha256)));
  for (const { name } of workshop.machines) {
    for (;;) {
      const { pairs } = pairPrints(after.prints, stored.prints);
      const print = turnsOn(after, name).find((turn) =>
        pairs.some((one) => isAlike(one.print, turn) && one.found.state !== "queued"),
      );
      if (!print) break;
      after = isHeld(print)
        ? started(after, print)
        : withPrint(after, print, { state: "failed", due: null });
    }
  }
  return after;
}

const WORDS = {
  ready: "ready",
  printing: "printing",
  paused: "paused",
  error: "error",
} satisfies Record<Machine["does"], string>;

const differs = (subject: string, expected: string, found: string): Discrepancy[] =>
  expected === found ? [] : [{ kind: "field-changed", subject, expected, found }];

const nameOf = ({ file, printer }: Pick<Print, "file" | "printer">) =>
  `print of ${file.name} on ${printer}`;

function visible({ state, known }: Print, { line, behind }: Machine, now: number): PrintState[] {
  if (known === null) return [state];
  if (line === "down") return [known];
  return behind !== null && now < behind ? [known, state] : [state];
}

function fileOf(
  print: Print,
  { fileId }: StoredPrint,
  models: Model[],
  prints: Print[],
): Discrepancy[] {
  const subject = `file of ${nameOf(print)}`;
  const holderOf = (id: number | null) =>
    models.find(({ kept }) => kept?.marks.some(({ file }) => file === id));
  const isUnknown = print.fileId === null || (print.outside && !holderOf(print.fileId));
  if (!isUnknown) return differs(subject, `file ${print.fileId}`, `file ${fileId}`);
  const holder = holderOf(fileId);
  if (holder) return print.model ? differs(subject, print.model, holder.name) : [];
  if (print.outside) return [];
  const owners = models.filter(
    ({ name, files, kept }) =>
      kept?.marks.some(({ file }) => file !== undefined) &&
      (print.model === null || name === print.model) &&
      files.some(({ sha256 }) => alike(sha256, print.file.sha256)),
  );
  const isOld = prints.some((one) => one.fileId === fileId);
  if (!owners.length || (isOld && !print.model)) return [];
  return differs(subject, owners.map(({ name }) => name).join(" or "), "in no Model");
}

const originOf = (outside: boolean) => (outside ? "the printer" : "PrintStash");

function printsOf(
  workshop: Workshop,
  stored: StoredWorkshop,
  models: Model[],
  now: number,
): Discrepancy[] {
  const { pairs, lost, extra } = pairPrints(workshop.prints, stored.prints);
  const changed = pairs.flatMap(({ print, found }) => {
    const states = visible(print, machineOf(workshop, print.printer), now);
    const gate = ENDED.has(found.state) ? print.gate : "none";
    return [
      ...differs(`printer of ${nameOf(print)}`, print.printer, found.printer),
      ...fileOf(print, found, models, workshop.prints),
      ...differs(`origin of ${nameOf(print)}`, originOf(print.outside), originOf(found.outside)),
      ...(states.includes(found.state)
        ? differs(`release of ${nameOf(print)}`, gate, found.gate)
        : differs(`state of ${nameOf(print)}`, states.join(" or "), found.state)),
      ...differs(`priority of ${nameOf(print)}`, print.priority, found.priority),
    ];
  });
  const amount = (list: Pick<Print, "file">[], file: Artifact) =>
    `${list.filter((one) => alike(one.file.sha256, file.sha256)).length} of this file`;
  return [
    ...changed,
    ...lost.map((print) => ({
      kind: "missing" as const,
      subject: nameOf(print),
      expected: print.state,
      found: "nowhere",
    })),
    ...extra.map((print) => ({
      kind: workshop.prints.some(({ file }) => alike(file.sha256, print.file.sha256))
        ? ("duplicated" as const)
        : ("unexpected" as const),
      subject: nameOf(print),
      expected: amount(workshop.prints, print.file),
      found: amount(stored.prints, print.file),
    })),
  ];
}

function orderOf(workshop: Workshop, stored: StoredWorkshop): Discrepancy[] {
  const { pairs } = pairPrints(workshop.prints, stored.prints);
  const placeOf = (print: Print) => pairs.find((pair) => pair.print === print)?.found;
  return workshop.machines.flatMap(({ name }) => {
    const waiting = queueOf(workshop).flatMap((print) => {
      const found = placeOf(print);
      if (print.printer !== name || print.anywhere || found?.state !== "queued") return [];
      return [{ file: print.file.name, at: stored.prints.indexOf(found) }];
    });
    const say = (prints: typeof waiting) => prints.map(({ file }) => file).join(" > ");
    const sorted = waiting.toSorted((a, b) => a.at - b.at);
    return differs(`queue of ${name}`, say(waiting), say(sorted));
  });
}

function overdue(workshop: Workshop, now: number): Discrepancy[] {
  return workshop.machines.flatMap(({ name }) => {
    const next = nextOn(workshop, name);
    if (!next || next.due === null || now <= next.due) return [];
    return [
      {
        kind: "command-missing" as const,
        subject: `start on ${name}`,
        expected: `${next.file.name}, whose turn it is`,
        found: "it still waits",
      },
    ];
  });
}

function receivedBy(
  { name, received }: Machine,
  found: StoredMachine,
  filed: (sha256: string) => string,
): Discrepancy[] {
  const same = (a: Receipt, b: Receipt) => a.command === b.command && a.sha256 === b.sha256;
  const absent = without(received, found.received, same);
  const surplus = without(found.received, received, same);
  const swapped = absent.flatMap((receipt) => {
    const at = surplus.findIndex(({ command }) => command === receipt.command);
    if (at < 0 || !receipt.sha256) return [];
    const [other] = surplus.splice(at, 1);
    return [{ receipt, other }];
  });
  const subject = (command: string) => `${command} on ${name}`;
  return [
    ...swapped.map(({ receipt, other }) => ({
      kind: "command-wrong-file" as const,
      subject: subject(receipt.command),
      expected: filed(receipt.sha256),
      found: filed(other.sha256),
    })),
    ...absent
      .filter((receipt) => !swapped.some((one) => one.receipt === receipt))
      .map(({ command, sha256 }) => ({
        kind: "command-missing" as const,
        subject: subject(command),
        expected: filed(sha256),
        found: "nothing",
      })),
    ...surplus.map(({ command, sha256 }) => ({
      kind: "command-extra" as const,
      subject: subject(command),
      expected: "nothing",
      found: filed(sha256),
    })),
  ];
}

function machinesOf(workshop: Workshop, stored: StoredWorkshop, now: number): Discrepancy[] {
  const names = new Map(
    [...workshop.prints, ...stored.prints].map(({ file }) => [short(file.sha256), file.name]),
  );
  const filed = (sha256: string) => names.get(short(sha256)) ?? (short(sha256) || "sent");
  const surplus = stored.machines.filter(
    ({ name }) => !workshop.machines.some((machine) => machine.name === name),
  );
  return [
    ...surplus.map(({ name }) => ({
      kind: "unexpected" as const,
      subject: `printer ${name}`,
      expected: "no such printer",
      found: "registered",
    })),
    ...workshop.machines.flatMap((machine): Discrepancy[] => {
      const { name, does, line, behind, drained, asks } = machine;
      const found = stored.machines.find((one) => one.name === name);
      if (!found)
        return [
          {
            kind: "missing",
            subject: `printer ${name}`,
            expected: "registered",
            found: "nowhere",
          },
        ];
      const running = workshop.prints.find(
        ({ printer, state }) => printer === name && isPrinting(state),
      );
      const isSettled = behind === null || now > behind;
      return [
        ...differs(`what ${name} does`, does, found.does),
        ...(running && found.prints !== null
          ? differs(`what ${name} prints`, filed(running.file.sha256), filed(found.prints))
          : []),
        ...(isSettled
          ? differs(`status of ${name}`, line === "down" ? "offline" : WORDS[does], found.status)
          : []),
        ...differs(`drain of ${name}`, String(drained), String(found.drained)),
        ...differs(`need of a release on ${name}`, String(asks), String(found.asks)),
        ...receivedBy(machine, found, filed),
      ];
    }),
  ];
}

const NEAR_S = 2;
const NEAR_G = 0.01;
const GRAMS_PER_MM = (Math.PI * (1.75 / 2) ** 2 * 1.24) / 1000;

function filamentOf(print: StoredPrint, { mm }: Run): Discrepancy[] {
  if (print.grams === undefined) return [];
  const taken = mm * GRAMS_PER_MM;
  if (Math.abs((print.grams ?? 0) - taken) <= NEAR_G) return [];
  const found = print.grams === null ? "unknown" : `${print.grams.toFixed(2)} g`;
  const which = print.state === "cancelled" ? "cancelled " : "";
  return differs(`filament of ${which}${nameOf(print)}`, `${taken.toFixed(2)} g`, found);
}

function durationOf(print: StoredPrint, run: Run): Discrepancy[] {
  const { seconds } = print;
  const subject = `duration of ${nameOf(print)}`;
  if (seconds === null)
    return print.state === "completed" ? differs(subject, `${run.seconds} s`, "unknown") : [];
  const isNear = [run.seconds, run.whole].some(
    (one) => one !== null && Math.abs(seconds - one) <= NEAR_S,
  );
  return isNear ? [] : differs(subject, `${run.seconds} s`, `${seconds} s`);
}

function sharedRuns(prints: StoredPrint[]): Discrepancy[] {
  return prints.flatMap((print, at) => {
    const first = prints.findIndex(
      ({ printer, run }) => run !== null && run === print.run && printer === print.printer,
    );
    if (first < 0 || first === at) return [];
    return [
      {
        kind: "duplicated" as const,
        subject: `run of ${nameOf(print)}`,
        expected: "a run of its own",
        found: `the run of ${nameOf(prints[first])}`,
      },
    ];
  });
}

function figuresOf(workshop: Workshop, { machines, prints }: StoredWorkshop): Discrepancy[] {
  const { pairs } = pairPrints(workshop.prints, prints);
  return pairs.flatMap(({ print: { said, began, state }, found: print }) => {
    if (said || !ENDED.has(print.state)) return [];
    const runs = machines.find(({ name }) => name === print.printer)?.runs ?? [];
    const run = runs.find(({ id }) => id === print.run);
    if (!run) {
      if (!began || state !== print.state) return [];
      return differs(`run of ${nameOf(print)}`, "one that the printer knows", print.run ?? "none");
    }
    if (run.seconds === null)
      return differs(`end of ${nameOf(print)}`, "it is still going on", print.state);
    return [...durationOf(print, run), ...filamentOf(print, run)];
  });
}

/**
 * Everything that the printers, or what PrintStash says of them, have wrong about a workshop. If
 * none is stored where one was, each of its printers is missing.
 */
export function compareWorkshop(
  workshop: Workshop | undefined,
  stored: StoredWorkshop | undefined,
  models: Model[],
  now = Date.now(),
): Discrepancy[] {
  if (!workshop) return [];
  const seen = stored ?? { machines: [], prints: [] };
  const expected = caughtUp(workshop, seen, models);
  return [
    ...machinesOf(expected, seen, now),
    ...printsOf(expected, seen, models, now),
    ...orderOf(expected, seen),
    ...overdue(expected, now),
    ...figuresOf(expected, seen),
    ...sharedRuns(seen.prints),
  ];
}

/** The printers that cannot be asked for anything now, as the public API addresses them. */
export const outOfReach = (
  workshop: Workshop | undefined,
  stored: StoredWorkshop | undefined,
): string[] =>
  (workshop?.machines ?? [])
    .filter(({ line, behind }) => line === "down" || behind !== null)
    .flatMap(({ name }) => stored?.machines.filter((found) => found.name === name) ?? [])
    .map(({ id }) => `printers/${id}`);

const startsIn = ({ received }: Pick<Machine, "received">) =>
  received.filter(({ command }) => /\bstart$/.test(command)).length;

/** The workshop as it is now, with what only the history of the user and the printers tells. */
export function adoptWorkshop(
  before: Workshop | undefined,
  stored: StoredWorkshop | undefined,
  models: Model[],
  now = Date.now(),
): Workshop | undefined {
  if (!stored) return undefined;
  const expected = before && caughtUp(before, stored, models);
  const { pairs } = pairPrints(expected?.prints ?? [], stored.prints);
  const machines = stored.machines.map((found): Machine => {
    const own = expected?.machines.find(({ name }) => name === found.name);
    const isHeard = own?.line !== "mute" || startsIn(found) === startsIn(own);
    const line = own && isHeard ? own.line : "up";
    const isSeen = found.status === (line === "down" ? "offline" : WORDS[found.does]);
    const isLate = pairs.some(
      ({ print, found: { state } }) =>
        print.printer === found.name && line !== "down" && state !== print.state,
    );
    return {
      name: found.name,
      does: found.does,
      asks: found.asks,
      drained: found.drained,
      line,
      behind: isSeen && !isLate ? null : (own?.behind ?? null),
      received: found.received,
    };
  });
  const prints = stored.prints.map((found): Print => {
    const own = pairs.find((pair) => pair.found === found)?.print;
    const isBehind = own !== undefined && own.known !== null && own.known === found.state;
    return {
      id: found.id,
      file: own?.file ?? found.file,
      fileId: found.fileId,
      model: null,
      printer: found.printer,
      state: isBehind ? own.state : found.state,
      known: isBehind ? own.known : null,
      priority: found.priority,
      gate: isBehind ? own.gate : found.gate,
      outside: found.outside,
      due: own?.due ?? null,
      anywhere: false,
      canRetry: found.canRetry,
      counted: ENDED.has(found.state),
      said: own?.said ?? false,
      began: own?.began ?? (found.run !== null || isPrinting(found.state)),
    };
  });
  const adopted = { machines, prints };
  const turns = machines.flatMap(({ name }) => nextOn(adopted, name) ?? []);
  return {
    machines,
    prints: prints.map((print) => ({
      ...print,
      due: turns.includes(print) ? (print.due ?? now + TURN_MS) : null,
    })),
  };
}

/** The files of the prints that have ended well since the observer last looked, one for each. */
export const endedWell = (workshop: Workshop, stored: StoredWorkshop): number[] =>
  pairPrints(workshop.prints, stored.prints)
    .pairs.filter(({ print, found }) => !print.counted && found.state === "completed")
    .map(({ print, found }) => print.fileId ?? found.fileId);

/** What the pages about printers must show. Each entry is a fact and all of its values. */
export function owedByWorkshop(
  address: string,
  { machines, prints }: StoredWorkshop,
): [string, string[]][] {
  const { pathname } = new URL(address, "http://page");
  const id = /^\/printers\/(\d+)$/.exec(pathname)?.[1];
  const machine = machines.find((one) => String(one.id) === id);
  const isActive = ({ state }: StoredPrint) => isPrinting(state);
  const word = (state: PrintState) => (state === "unknown" ? "failed" : state);
  const row = ({ file, printer, state }: StoredPrint) =>
    `${file.name} on ${printer}: ${word(state)}`;
  const queued = prints.filter(({ state }) => state === "queued");
  const active = prints.filter(isActive);
  const own = prints.filter(({ printer }) => printer === machine?.name);
  return [
    ["queued prints", queued.map(row)],
    ["order of the queue", queued.length ? [queued.map(({ file }) => file.name).join(" > ")] : []],
    ["active prints", active.map(row)],
    [
      "recent prints",
      prints.filter(({ state }) => ENDED.has(state) || state === "unknown").map(row),
    ],
    ["number of queued prints", [String(queued.length)]],
    ["number of active prints", [String(active.length)]],
    ["printers", machines.map(({ name, status }) => `${name}: ${status}`)],
    ...(machine
      ? ([
          ["status of the printer", [machine.status]],
          [
            "current print",
            machine.status === "offline"
              ? []
              : own.filter(isActive).map(({ file, state }) => `${file.name}: ${state}`),
          ],
          ["runs of the printer", own.map(({ file, state }) => `${file.name}: ${word(state)}`)],
        ] satisfies [string, string[]][])
      : []),
  ];
}
