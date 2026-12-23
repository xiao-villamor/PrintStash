import type { ActsOf, Situation } from "../domains.ts";
import { openPrinters, showView } from "./page.ts";
import {
  onPrinter,
  onPrinters,
  onQueue,
  TABS,
  VIEWS,
  type PrintingStep,
  type PrintingSteps,
} from "./steps.ts";

type Looks = Pick<
  PrintingSteps,
  "open-printers" | "open-queue" | "show-queue" | "open-printer" | "show-printer"
>;

const LABEL = { status: "Status", files: "Files", jobs: "Jobs" } as const;

/** The acts that only look at printers and prints. */
export const looks: ActsOf<Looks> = {
  "open-printers": {
    does: "look",
    weight: 6,
    leadsTo: onPrinters,
    look: (page) => openPrinters(page, "Fleet"),
  },
  "open-queue": {
    does: "look",
    weight: 6,
    leadsTo: onQueue,
    look: (page) => openPrinters(page, "Queue"),
  },
  "show-queue": {
    does: "look",
    weight: 5,
    where: onQueue,
    leadsTo: onQueue,
    look: async (page, { view }) => void (await showView(page, view)),
  },
  "open-printer": {
    does: "look",
    weight: 80,
    where: onPrinters,
    leadsTo: ({ printer }) => onPrinter(printer),
    look: async (page, { printer }) => {
      const main = page.getByRole("main");
      return main.getByRole("article").getByRole("link", { name: printer, exact: true }).click();
    },
  },
  "show-printer": {
    does: "look",
    weight: 60,
    where: ({ printer }) => onPrinter(printer),
    leadsTo: ({ printer, tab }) => onPrinter(printer, tab),
    look: (page, { tab }) =>
      page.getByRole("main").getByRole("tab", { name: LABEL[tab], exact: true }).click(),
  },
};

/** The pages about printers that the navigation opens from anywhere. */
export const doors = ({ world }: Situation): PrintingStep[] =>
  world.workshop ? [{ act: "open-printers" }, { act: "open-queue" }] : [];

/** What the user can look at from the open page. */
export function looksAt({ world: { workshop }, place }: Situation): PrintingStep[] {
  if (!workshop) return [];
  if (place.page === "queue") return VIEWS.map((view) => ({ act: "show-queue", view }));
  if (place.page === "printers")
    return workshop.machines.map(({ name }) => ({ act: "open-printer", printer: name }));
  if (place.page !== "printer") return [];
  return TABS.filter((tab) => tab !== place.tab).map((tab) => ({
    act: "show-printer",
    printer: place.printer,
    tab,
  }));
}
