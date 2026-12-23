import type { Artifact } from "../../observer/world.ts";
import type { Priority } from "../../observer/workshop.ts";
import type { StepOf } from "../act.ts";

type OfPrint = { file: string; printer: string };
type OfPrinter = { printer: string };

/** What a step about printers, the queue and prints holds, for each act. */
export type PrintingSteps = {
  "open-printers": Record<never, never>;
  "open-queue": Record<never, never>;
  "show-queue": { view: QueueView };
  "open-printer": OfPrinter;
  "show-printer": OfPrinter & { tab: PrinterTab };
  "queue-print": {
    model: string;
    file: Artifact;
    printer: string;
    copies: number;
    priority: Priority;
  };
  "record-print": {
    model: string;
    file: Artifact;
    printer: string;
    as: "completed" | "failed";
  };
  "send-file": { model: string; file: Artifact; printer: string };
  "send-print": { model: string; file: Artifact; printer: string };
  "start-file": { file: Artifact; printer: string };
  "delete-file": { file: Artifact; printer: string };
  "pause-print": OfPrinter;
  "resume-print": OfPrinter;
  "cancel-print": OfPrinter;
  "remove-print": OfPrint;
  "move-print": OfPrint & { up: boolean };
  "reroute-print": OfPrint & { to: string };
  "prioritize-print": OfPrint & { priority: Priority };
  "retry-print": OfPrint;
  "resolve-print": OfPrint & { as: "cancelled" | "failed" };
  "confirm-print": OfPrint;
  "release-printer": OfPrint;
  "hold-printer": OfPrint;
  "drain-printer": OfPrinter;
  "undrain-printer": OfPrinter;
  "printer-finishes": OfPrinter;
  "printer-fails": OfPrinter;
  "printer-pauses": OfPrinter;
  "printer-resumes": OfPrinter;
  "printer-cancels": OfPrinter;
  "printer-starts": { file: Artifact; printer: string };
  "printer-is-cleared": OfPrinter;
  "printer-goes-offline": OfPrinter;
  "printer-returns": OfPrinter;
  "printer-gets-slow": OfPrinter;
  "printer-goes-mute": OfPrinter;
  "await-printer": OfPrinter;
};

export type PrintingStep = StepOf<PrintingSteps>;

export const VIEWS = ["Queued", "Active", "Recent"] as const;
export type QueueView = (typeof VIEWS)[number];

export const TABS = ["status", "files", "jobs"] as const;
export type PrinterTab = (typeof TABS)[number];

export type PrintingPlace =
  | { page: "printers" }
  | { page: "queue" }
  | { page: "maintenance" }
  | { page: "printer"; printer: string; tab: PrinterTab };

export const onQueue = (): PrintingPlace => ({ page: "queue" });
export const onPrinters = (): PrintingPlace => ({ page: "printers" });
export const onPrinter = (printer: string, tab: PrinterTab = "status"): PrintingPlace => ({
  page: "printer",
  printer,
  tab,
});
/** The pages that show what a printer does. */
export const pagesOf = (printer: string): PrintingPlace[] => [
  onPrinters(),
  onQueue(),
  onPrinter(printer),
];
