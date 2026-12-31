import type { DomainOf, Situation } from "../domains.ts";
import { changesOfPrinter, changesOfPrinters, controlActs, sendable } from "./control.ts";
import { doors, looks, looksAt } from "./looks.ts";
import { happenings, machineActs, owedStarts } from "./machine.ts";
import { changesInQueue, queueable, queueActs, recordable, waitingIn } from "./queue.ts";
import { TABS, type PrintingStep, type PrintingSteps } from "./steps.ts";
import { given, stock } from "./stock.ts";

function changes({ world, whole, place, serial }: Situation): PrintingStep[] {
  const { workshop } = world;
  const here = (): PrintingStep[] => {
    if (!workshop) return [];
    if (place.page === "model")
      return [
        ...queueable(world, place.model, serial),
        ...recordable(world, place.model, serial),
        ...sendable(world, place.model),
      ];
    if (place.page === "queue") return changesInQueue(workshop);
    if (place.page === "printer") return changesOfPrinter(workshop, place.printer, place.tab);
    return place.page === "printers" || place.page === "maintenance"
      ? changesOfPrinters(workshop)
      : [];
  };
  return [...here(), ...(whole.workshop ? happenings(whole.workshop) : [])];
}

function theirs({ whole: world, serial }: Situation): PrintingStep[] {
  const { workshop } = world;
  if (!workshop) return [];
  return [
    ...world.models.flatMap(({ name }) => [
      ...queueable(world, name, serial),
      ...recordable(world, name, serial),
    ]),
    ...waitingIn(workshop).map(({ file, printer }) => ({
      act: "remove-print" as const,
      file: file.name,
      printer,
    })),
    ...workshop.machines.flatMap(({ name }) =>
      changesOfPrinter(workshop, name, "status").filter(({ act }) => act === "cancel-print"),
    ),
    ...changesInQueue(workshop).filter(({ act }) => act === "release-printer"),
  ];
}

function wayTo(place: Situation["place"]): PrintingStep[] | null {
  if (place.page === "printers" || place.page === "maintenance") return [{ act: "open-printers" }];
  if (place.page === "queue") return [{ act: "open-queue" }];
  if (place.page !== "printer") return null;
  const { printer, tab } = place;
  return [
    { act: "open-printers" },
    { act: "open-printer", printer },
    ...(tab === "status" ? [] : [{ act: "show-printer" as const, printer, tab }]),
  ];
}

/** Printers, their queue, what they print, and its history. */
export const printing: DomainOf<PrintingSteps> = {
  acts: { ...looks, ...queueActs, ...controlActs, ...machineActs },
  doors,
  looks: looksAt,
  changes,
  theirs,
  needs: () => [],
  owes: ({ whole: { workshop } }) => (workshop ? owedStarts(workshop) : []),
  placeAt: ({ pathname, searchParams }, { workshop }) => {
    const tab = searchParams.get("tab");
    if (pathname === "/printers") {
      if (tab === null || tab === "fleet") return { page: "printers" };
      return tab === "queue" || tab === "maintenance" ? { page: tab } : null;
    }
    const id = /^\/printers\/(\d+)$/.exec(pathname)?.[1];
    const printer = workshop?.machines.find((one) => String(one.id) === id)?.name;
    const shown = TABS.find((one) => one === (tab ?? "status"));
    return printer && shown ? { page: "printer", printer, tab: shown } : null;
  },
  wayTo,
  stateOf: ({ whole: { workshop } }) =>
    (workshop?.machines ?? []).map(({ name, does, drained, line, behind }) => [
      does,
      drained,
      line,
      behind !== null,
      ...["queued", "completed", "failed", "cancelled"].map((state) =>
        Math.min(
          workshop?.prints.filter((one) => one.printer === name && one.state === state).length ?? 0,
          2,
        ),
      ),
      workshop?.prints.some((one) => one.printer === name && one.gate === "pending") ?? false,
    ]),
  drafts: () => [],
  putAway: async () => undefined,
  stock,
  before: () => [],
  given,
};

/** Steps of the Library that lead to what can be printed. */
export const ROADS: ReadonlySet<string> = new Set([
  "open-library",
  "open-collection",
  "open-model",
]);
