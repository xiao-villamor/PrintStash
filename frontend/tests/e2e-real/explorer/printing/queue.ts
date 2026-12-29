import {
  isCalm,
  isPrinting,
  nextOn,
  queueOf,
  runningOn,
  type Print,
  type PrintRef,
  type Workshop,
} from "../../observer/workshop.ts";
import type { World } from "../../observer/world.ts";
import { always } from "../act.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { openTab } from "../library/page.ts";
import { onModel } from "../library/steps.ts";
import {
  choosePrinter,
  fileId,
  openPrepare,
  prepare,
  pressInRow,
  printerId,
  waitingId,
} from "./page.ts";
import { onPrinter, onQueue, pagesOf, type PrintingStep, type PrintingSteps } from "./steps.ts";

type Changes = Pick<
  PrintingSteps,
  | "queue-print"
  | "record-print"
  | "remove-print"
  | "move-print"
  | "reroute-print"
  | "prioritize-print"
  | "retry-print"
  | "resolve-print"
  | "confirm-print"
  | "release-printer"
  | "hold-printer"
>;

const refOf = ({ file, printer }: PrintRef): PrintRef => ({ file, printer });
const OUTCOME = { completed: "Success", failed: "Failed" } as const;
const LABEL = { rush: "Rush", normal: "Normal", low: "Low" } as const;

/** The acts that fill the queue, change it, and let a printer go on with it. */
export const queueActs: ActsOf<Changes> = {
  "queue-print": {
    does: "change",
    isAdministrators: true,
    weight: 20,
    where: ({ model }) => onModel(model),
    asks: ({ model, file, printer, copies, priority }) => ({
      do: "queue-print",
      model,
      file,
      printer,
      copies,
      priority,
    }),
    fit: ({ model, printer }, wanted) =>
      model === wanted.model && printer === wanted.printer ? wanted : null,
    changes: ({ printer }) => pagesOf(printer),
    simpler: (step) => [
      ...(step.copies > 1 ? [{ ...step, copies: 1 }] : []),
      ...(step.priority === "normal" ? [] : [{ ...step, priority: "normal" as const }]),
    ],
    prepare: async (page, { printer, copies, priority }, { twice }) => {
      const dialog = await openPrepare(page);
      await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await choosePrinter(page, dialog, printer);
      await dialog.getByRole("spinbutton", { name: "Copies" }).fill(String(copies));
      await dialog.getByRole("radio", { name: LABEL[priority], exact: true }).click();
      return {
        ...clicking(button(dialog, "Add to queue"), twice),
        after: () => dialog.waitFor({ state: "hidden" }),
      };
    },
    repeat: async (page) => {
      const send = button(prepare(page), "Add to queue");
      return (await send.isVisible()) ? clicking(send, false) : null;
    },
    byColleague: async (desk, { file, printer, copies, priority }) => {
      const asked = {
        file_id: fileId(desk, file),
        printer_id: printerId(desk, printer),
        strategy: "manual",
        priority,
      };
      const path = copies > 1 ? "fleet/batches" : "fleet/queue";
      const body = copies > 1 ? { ...asked, quantity: copies } : asked;
      await desk.call("POST", path, JSON.stringify(body));
    },
  },
  "record-print": {
    does: "change",
    isAdministrators: true,
    weight: 4,
    where: ({ model }) => onModel(model),
    asks: ({ model, file, printer, as }) => ({
      do: "record-print",
      model,
      file,
      printer,
      state: as,
    }),
    fit: ({ model, printer }, wanted) =>
      model === wanted.model && printer === wanted.printer ? wanted : null,
    changes: ({ printer }) => [onQueue(), onPrinter(printer, "jobs")],
    prepare: async (page, { printer, as }, { twice }) => {
      await openTab(page, "Overview");
      await button(page.getByRole("main"), "Record result").click();
      const dialog = page.getByRole("dialog", { name: "Record result", exact: true });
      const outcome = dialog.getByRole("radio", { name: OUTCOME[as], exact: true });
      const unlisted = dialog.getByRole("radio", {
        name: "Another print that is not listed",
        exact: true,
      });
      await unlisted.or(outcome).first().waitFor();
      if (await unlisted.isVisible()) await unlisted.check();
      await outcome.click();
      await choosePrinter(page, dialog, printer);
      return clicking(button(dialog, "Save record"), twice);
    },
    byColleague: async (desk, { model, file, printer, as }) => {
      const held = desk.stored.models.find(({ name }) => name === model);
      const asked = {
        file_id: fileId(desk, file),
        printer_id: printerId(desk, printer),
        state: as,
      };
      await desk.call("POST", `models/${held?.id}/print-jobs`, JSON.stringify(asked));
    },
  },
  "remove-print": {
    does: "change",
    isAdministrators: true,
    weight: 8,
    where: onQueue,
    asks: (step) => ({ do: "remove-print", print: refOf(step) }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, step, { twice }) => {
      const row = await pressInRow(page, "Queued", step, /^Delete /, false);
      await row.press();
      return clicking(button(page.getByRole("dialog"), "Delete job"), twice);
    },
    byColleague: async (desk, { file, printer }) =>
      void (await desk.call("DELETE", `fleet/queue/${waitingId(desk, file, printer)}`)),
  },
  "move-print": {
    does: "change",
    isAdministrators: true,
    weight: 6,
    canDouble: false,
    where: onQueue,
    asks: (step) => ({ do: "move-print", print: refOf(step), up: step.up }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: (page, step, { twice }) =>
      pressInRow(page, "Queued", step, step.up ? /^Move .* up$/ : /^Move .* down$/, twice),
  },
  "reroute-print": {
    does: "change",
    isAdministrators: true,
    weight: 8,
    where: onQueue,
    asks: (step) => ({ do: "edit-print", print: refOf(step), set: { printer: step.to } }),
    changes: ({ printer, to }) => [...pagesOf(printer), onPrinter(to)],
    prepare: async (page, step, { twice }) => {
      await (await pressInRow(page, "Queued", step, /^Edit /, false)).press();
      const dialog = page.getByRole("dialog", { name: "Edit queue job", exact: true });
      await dialog
        .getByRole("combobox", { name: "Printer", exact: true })
        .selectOption({ label: step.to });
      return clicking(button(dialog, "Save job"), twice);
    },
  },
  "prioritize-print": {
    does: "change",
    isAdministrators: true,
    weight: 5,
    where: onQueue,
    asks: (step) => ({ do: "edit-print", print: refOf(step), set: { priority: step.priority } }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, step, { twice }) => {
      await (await pressInRow(page, "Queued", step, /^Edit /, false)).press();
      const dialog = page.getByRole("dialog", { name: "Edit queue job", exact: true });
      await dialog
        .getByRole("combobox", { name: "Priority", exact: true })
        .selectOption({ label: LABEL[step.priority] });
      return clicking(button(dialog, "Save job"), twice);
    },
  },
  "retry-print": {
    does: "change",
    isAdministrators: true,
    weight: 10,
    where: onQueue,
    asks: (step) => ({ do: "retry-print", print: refOf(step) }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: (page, step, { twice }) => pressInRow(page, "Recent", step, "Retry", twice),
  },
  "resolve-print": {
    does: "change",
    isAdministrators: true,
    weight: 5,
    where: onQueue,
    asks: ({ printer }) => ({ do: "control-print", printer, control: "cancel" }),
    isRefused: always,
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, step, { twice }) => {
      await (await pressInRow(page, "Active", step, "Resolve", false)).press();
      return clicking(button(page.getByRole("dialog"), `Mark ${step.as}`), twice);
    },
  },
  "confirm-print": {
    does: "change",
    isAdministrators: true,
    weight: 8,
    where: onQueue,
    asks: (step) => ({ do: "confirm-print", print: refOf(step) }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, step, { twice }) => {
      const name = "Resolve print outcome";
      await (await pressInRow(page, "Recent", step, name, false)).press();
      return clicking(button(page.getByRole("dialog", { name }), "Printed"), twice);
    },
  },
  "release-printer": {
    does: "change",
    isAdministrators: true,
    weight: 10,
    where: onQueue,
    asks: (step) => ({ do: "decide-print", print: refOf(step), decision: "release" }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: (page, step, { twice }) => pressInRow(page, "Recent", step, "Release", twice),
    byColleague: async (desk, { file, printer }) => {
      const waits = desk.stored.workshop?.prints.find(
        (print) =>
          print.gate === "pending" && print.file.name === file && print.printer === printer,
      );
      const path = `fleet/queue/${waits?.id}/operator-decision`;
      await desk.call("POST", path, JSON.stringify({ action: "release" }));
    },
  },
  "hold-printer": {
    does: "change",
    isAdministrators: true,
    weight: 4,
    where: onQueue,
    asks: (step) => ({ do: "decide-print", print: refOf(step), decision: "hold" }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: (page, step, { twice }) => pressInRow(page, "Recent", step, "Hold", twice),
  },
};

const refTo = ({ file, printer }: Print) => ({ file: file.name, printer });

/** Whether a print is about to start, so that nobody can count on it to wait. */
export const isDue = (workshop: Workshop, print: Print) =>
  nextOn(workshop, print.printer) === print;

/** The first print of each file and printer that waits and goes on waiting. */
export const waitingIn = (workshop: Workshop): Print[] =>
  queueOf(workshop).filter(
    (print, at, all) =>
      !isDue(workshop, print) &&
      all.findIndex((one) => one.file.name === print.file.name && one.printer === print.printer) ===
        at,
  );

/** How a Model can be put in the queue. The dialog prints the only file that it has. */
export function queueable({ workshop, models }: World, name: string, serial: number) {
  const files = models.find((one) => one.name === name)?.files ?? [];
  const [file, ...others] = files.filter(({ name: one }) => one.endsWith(".gcode"));
  if (!workshop || !file || others.length) return [];
  const priority = (["normal", "normal", "rush", "low"] as const)[serial % 4];
  return workshop.machines.map(({ name: printer }) => ({
    act: "queue-print" as const,
    model: name,
    file: { name: file.name, sha256: file.sha256 },
    printer,
    copies: serial % 3 === 0 ? 2 : 1,
    priority,
  }));
}

/** What can be written down about prints of a Model that PrintStash did not see. */
export const recordable = (world: World, name: string, serial: number): PrintingStep[] =>
  queueable(world, name, serial).map(({ model, file, printer }) => ({
    act: "record-print",
    model,
    file,
    printer,
    as: serial % 2 ? "failed" : "completed",
  }));

/** What can be changed on the page of the queue. */
export function changesInQueue(workshop: Workshop): PrintingStep[] {
  const waiting = waitingIn(workshop);
  const queue = queueOf(workshop);
  const moves = waiting.flatMap((print) => {
    const lane = queue.filter(({ priority }) => priority === print.priority);
    const at = lane.indexOf(print);
    const canSwap = (other: Print | undefined) => other !== undefined && !isDue(workshop, other);
    return [
      ...(canSwap(lane[at - 1]) ? [{ act: "move-print" as const, ...refTo(print), up: true }] : []),
      ...(canSwap(lane[at + 1])
        ? [{ act: "move-print" as const, ...refTo(print), up: false }]
        : []),
    ];
  });
  const ended = workshop.prints.filter(
    (print, at, all) =>
      all.findIndex(
        (one) =>
          one.file.name === print.file.name &&
          one.printer === print.printer &&
          one.state !== "queued" &&
          !isPrinting(one.state),
      ) === at,
  );
  return [
    ...waiting.flatMap((print): PrintingStep[] => [
      { act: "remove-print", ...refTo(print) },
      ...workshop.machines
        .filter(({ name }) => name !== print.printer)
        .map(({ name }) => ({ act: "reroute-print" as const, ...refTo(print), to: name })),
      {
        act: "prioritize-print",
        ...refTo(print),
        priority: print.priority === "rush" ? "normal" : "rush",
      },
    ]),
    ...moves,
    ...workshop.machines.flatMap(({ name, line, behind }): PrintingStep[] => {
      const running = runningOn(workshop, name);
      if (!running || line !== "up" || behind !== null) return [];
      return [
        { act: "resolve-print", ...refTo(running), as: "cancelled" },
        { act: "resolve-print", ...refTo(running), as: "failed" },
      ];
    }),
    ...workshop.prints
      .filter(({ state, printer }) => state === "unknown" && isCalm(workshop, printer))
      .map((print) => ({ act: "confirm-print" as const, ...refTo(print) })),
    ...ended.flatMap((print): PrintingStep[] => {
      if (print.gate === "pending")
        return [
          { act: "release-printer", ...refTo(print) },
          { act: "hold-printer", ...refTo(print) },
        ];
      return print.canRetry ? [{ act: "retry-print", ...refTo(print) }] : [];
    }),
  ];
}
