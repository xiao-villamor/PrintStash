import {
  isCalm,
  TURN_MS,
  type Happening,
  type Line,
  type Workshop,
} from "../../observer/workshop.ts";
import type { Artifact } from "../../observer/world.ts";
import type { Change, StepOf } from "../act.ts";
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

const happens = <Name extends OfPrinter>(weight: number, what: Happening): EventOf<Name> => ({
  does: "change",
  isApart: true,
  weight,
  asks: ({ printer }) => ({ do: "happen", printer, what, file: null }),
  changes: ({ printer }) => pagesOf(printer),
  prepare: async (_page, { printer }, { bench }) => ({
    press: async () => bench?.act(printer, what === "start" ? "start" : what),
  }),
});

const joins = <Name extends OfPrinter>(weight: number, line: Line): EventOf<Name> => ({
  does: "change",
  isApart: true,
  weight,
  asks: ({ printer }) => ({ do: "connect", printer, line }),
  changes: ({ printer }) => pagesOf(printer),
  prepare: async (_page, { printer }, { bench }) => ({
    press: async () => bench?.connect(printer, line),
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
      press: async () => bench?.act(printer, "start", file.sha256),
    }),
  },
  "await-printer": {
    does: "change",
    isApart: true,
    weight: 14,
    patienceMs: TURN_MS,
    asks: ({ printer }) => ({ do: "await-printer", printer }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async () => ({ press: async () => undefined }),
  },
};

const HAPPENS = {
  ready: [],
  printing: ["printer-finishes", "printer-fails", "printer-pauses", "printer-cancels"],
  paused: ["printer-resumes", "printer-cancels"],
  error: ["printer-is-cleared"],
} as const;

/** What can happen at the printers now, whatever page is open. */
export function happenings(workshop: Workshop): PrintingStep[] {
  return workshop.machines.flatMap(({ name: printer, does, line, behind }): PrintingStep[] => {
    const isGone = line === "down";
    const missed = workshop.prints.some((print) => print.printer === printer && print.known);
    if (!isGone && !isCalm(workshop, printer)) return [{ act: "await-printer", printer }];
    const files: Artifact[] = does === "ready" && !isGone ? heldBy(workshop, printer) : [];
    return [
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
