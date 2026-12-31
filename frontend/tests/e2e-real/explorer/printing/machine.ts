import type { Bench } from "../../harness/bench.ts";
import {
  isCalm,
  nextOn,
  TURN_MS,
  type Happening,
  type Line,
  type Workshop,
} from "../../observer/workshop.ts";
import type { Artifact } from "../../observer/world.ts";
import type { Change, Owed, StepOf } from "../act.ts";
import type { ActsOf, Bare, Place } from "../domains.ts";
import { heldBy } from "./control.ts";
import { pagesOf, type PrintingStep, type PrintingSteps } from "./steps.ts";

type Events = Pick<
  PrintingSteps,
  | "printer-finishes"
  | "printer-fails"
  | "printer-pauses"
  | "printer-resumes"
  | "printer-cancels"
  | "printer-starts"
  | "printer-is-cleared"
  | "printer-goes-offline"
  | "printer-returns"
  | "printer-gets-slow"
  | "printer-goes-mute"
  | "await-printer"
>;
type EventOf<Name extends keyof Events> = Change<StepOf<Events, Name>, Place, Bare>;
type OfPrinter = Exclude<keyof Events, "printer-starts">;

function at(bench: Bench | null): Bench {
  if (!bench) throw new Error("Nothing can happen at a printer without a bench");
  return bench;
}

const happens = <Name extends OfPrinter>(weight: number, what: Happening): EventOf<Name> => ({
  does: "change",
  isApart: true,
  weight,
  asks: ({ printer }) => ({ do: "happen", printer, what, file: null }),
  changes: ({ printer }) => pagesOf(printer),
  prepare: async (_page, { printer }, { bench }) => ({
    control: null,
    press: async () => at(bench).act(printer, what === "start" ? "start" : what),
  }),
});

const joins = <Name extends OfPrinter>(weight: number, line: Line): EventOf<Name> => ({
  does: "change",
  isApart: true,
  weight,
  asks: ({ printer }) => ({ do: "connect", printer, line }),
  changes: ({ printer }) => pagesOf(printer),
  prepare: async (_page, { printer }, { bench }) => ({
    control: null,
    press: async () => at(bench).connect(printer, line),
  }),
});

/**
 * What a printer does by itself, or somebody at its own screen, while the user looks at any page.
 *
 * `await-printer` does nothing: from then on what a printer still owes must happen, such as the
 * start of the print whose turn it is, and the observer has the patience for it.
 */
export const machineActs: ActsOf<Events> = {
  "printer-finishes": happens(12, "finish"),
  "printer-fails": happens(6, "fail"),
  "printer-pauses": happens(4, "pause"),
  "printer-resumes": happens(6, "resume"),
  "printer-cancels": happens(4, "cancel"),
  "printer-is-cleared": happens(8, "clear"),
  "printer-goes-offline": joins(4, "down"),
  "printer-returns": joins(12, "up"),
  "printer-gets-slow": joins(3, "slow"),
  "printer-goes-mute": joins(8, "mute"),
  "printer-starts": {
    does: "change",
    isApart: true,
    weight: 5,
    asks: ({ file, printer }) => ({ do: "happen", printer, what: "start", file }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (_page, { file, printer }, { bench }) => ({
      control: null,
      press: async () => at(bench).act(printer, "start", file.sha256),
    }),
  },
  "await-printer": {
    does: "change",
    isApart: true,
    weight: 14,
    withinMs: TURN_MS,
    asks: ({ printer }) => ({ do: "await-printer", printer }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async () => ({ control: null, press: async () => undefined }),
  },
};

/** The starts whose turn it is, or will be once PrintStash finds their printer again. */
export const owedStarts = (workshop: Workshop): Owed<PrintingStep>[] =>
  workshop.machines.flatMap(({ name: printer }) => {
    const next = nextOn(workshop, printer, true);
    if (!next) return [];
    const what = `the start of ${next.file.name} on ${printer}`;
    return [{ step: { act: "await-printer" as const, printer }, what }];
  });

const HAPPENS = {
  ready: [],
  printing: ["printer-finishes", "printer-fails", "printer-pauses", "printer-cancels"],
  paused: ["printer-resumes", "printer-cancels"],
  error: ["printer-is-cleared"],
} as const;

/**
 * What can happen at the printers now, whatever page is open. Once a print ended out of reach,
 * somebody may take it from the screen, so that only the history of the printer tells of it.
 */
export function happenings(workshop: Workshop): PrintingStep[] {
  return workshop.machines.flatMap(({ name: printer, does, line, behind }): PrintingStep[] => {
    const isGone = line === "down";
    const missed = workshop.prints.some((print) => print.printer === printer && print.known);
    const isOver = missed && isGone && does === "ready";
    if (!isGone && !isCalm(workshop, printer)) return [{ act: "await-printer", printer }];
    const files: Artifact[] = does === "ready" && !isGone ? heldBy(workshop, printer) : [];
    return [
      ...(isOver ? [{ act: "printer-is-cleared" as const, printer }] : []),
      ...(missed ? [] : HAPPENS[does].map((act) => ({ act, printer }))),
      ...files.map((file) => ({ act: "printer-starts" as const, printer, file })),
      ...(isGone ? [{ act: "printer-returns" as const, printer }] : []),
      ...(!isGone ? [{ act: "printer-goes-offline" as const, printer }] : []),
      ...(line === "up" && behind === null
        ? [
            { act: "printer-gets-slow" as const, printer },
            { act: "printer-goes-mute" as const, printer },
          ]
        : []),
      ...(line === "slow" ? [{ act: "printer-returns" as const, printer }] : []),
    ];
  });
}
