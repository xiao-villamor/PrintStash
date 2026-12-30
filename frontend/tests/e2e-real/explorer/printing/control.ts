import { alike, isCalm, machineOf, type Workshop } from "../../observer/workshop.ts";
import type { Artifact } from "../../observer/world.ts";
import type { Locator, Page } from "@playwright/test";
import type { Press } from "../act.ts";
import { button, clicking } from "../controls.ts";
import type { ActsOf } from "../domains.ts";
import { onModel } from "../library/steps.ts";
import { chooseDestination, openPrepare, openPrinters, printerId } from "./page.ts";
import { onPrinter, onPrinters, pagesOf, type PrintingStep, type PrintingSteps } from "./steps.ts";
import { queueable } from "./queue.ts";
import type { World } from "../../observer/world.ts";
import { chosen, isOccupied, sendAnyway, startAnyway, withheld, type Choice } from "./withheld.ts";

type Changes = Pick<
  PrintingSteps,
  | "send-file"
  | "send-print"
  | "start-file"
  | "delete-file"
  | "pause-print"
  | "resume-print"
  | "cancel-print"
  | "drain-printer"
  | "undrain-printer"
>;

async function openSend(page: Page, printer: string): Promise<Locator> {
  const dialog = await openPrepare(page);
  await dialog.getByRole("radio", { name: "Send now", exact: true }).click();
  await chooseDestination(page, dialog, printer);
  return dialog;
}

const STARTS = "Start print immediately";
const HAS_PRINT = /^(A print is paused on this printer|This printer is printing)\./;

async function isOffered(offer: Locator, reason: Locator): Promise<boolean> {
  await offer.or(reason).first().waitFor();
  return offer.isVisible();
}

const choose = <T>(page: Page, printer: string, look: Choice<T>["look"]) =>
  chosen({
    look,
    isOccupied: () => isOccupied(page, printer),
    reload: async () => void (await page.reload()),
  });

async function chosenFile(page: Page, { name }: Artifact): Promise<Locator> {
  const files = page.getByRole("region", { name: "Printer files", exact: true });
  const row = files.getByRole("row").filter({ hasText: name.replace(/\.gcode$/, "__vault-") });
  await row.getByRole("button").first().click();
  return files.getByRole("complementary", { name: "Selected file" });
}

async function route(page: Page, printer: string, name: string, twice: boolean): Promise<Press> {
  await openPrinters(page, "Maintenance");
  await button(page.getByRole("main"), `More actions for ${printer}`).click();
  return clicking(page.getByRole("menuitem", { name, exact: true }), twice);
}

const command = (page: Page, name: string) =>
  button(page.getByRole("region", { name: "Current job", exact: true }), name);

/** The acts that send something to a printer at once, or stop it taking more. */
export const controlActs: ActsOf<Changes> = {
  "send-file": {
    does: "change",
    isAdministrators: true,
    weight: 8,
    where: ({ model }) => onModel(model),
    asks: ({ model, file, printer }) => ({ do: "send-print", model, file, printer, start: false }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, { printer }, { twice }) => {
      const dialog = await openSend(page, printer);
      const start = dialog.getByRole("checkbox", { name: STARTS });
      if (await start.isChecked()) await start.uncheck();
      return clicking(button(dialog, "Send to printer"), twice);
    },
  },
  "send-print": {
    does: "change",
    isAdministrators: true,
    weight: 40,
    where: ({ model }) => onModel(model),
    asks: ({ model, file, printer }) => ({ do: "send-print", model, file, printer, start: true }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, { file, printer }, { twice }) => {
      const look = async () => {
        const dialog = await openSend(page, printer);
        const start = dialog.getByRole("checkbox", { name: STARTS, disabled: false });
        const reason = dialog.getByText(`Printing or paused: ${printer}.`);
        return { offers: await isOffered(start, reason), seen: { dialog, start, reason } };
      };
      const { offers, seen } = await choose(page, printer, look);
      const { dialog, start, reason } = seen;
      if (!offers)
        return withheld(
          () => reason.waitFor(),
          () => sendAnyway(page, file, printer),
        );
      await start.check();
      return clicking(button(dialog, "Send & start print"), twice);
    },
  },
  "start-file": {
    does: "change",
    isAdministrators: true,
    weight: 40,
    where: ({ printer }) => onPrinter(printer, "files"),
    asks: ({ file, printer }) => ({ do: "start-file", file, printer }),
    changes: ({ printer }) => pagesOf(printer),
    leaves: ({ printer }) => onPrinter(printer),
    prepare: async (page, { file, printer }, { twice }) => {
      const look = async () => {
        const held = await chosenFile(page, file);
        const start = held.getByRole("button", { name: "Start", exact: true, disabled: false });
        const reason = held.getByText(HAS_PRINT);
        return { offers: await isOffered(start, reason), seen: { start, reason } };
      };
      const { offers, seen } = await choose(page, printer, look);
      const { start, reason } = seen;
      if (!offers)
        return withheld(
          () => reason.waitFor(),
          () => startAnyway(page, file, printer),
        );
      return clicking(start, twice);
    },
  },
  "delete-file": {
    does: "change",
    isAdministrators: true,
    weight: 12,
    where: ({ printer }) => onPrinter(printer, "files"),
    asks: ({ file, printer }) => ({ do: "delete-file", file, printer }),
    changes: () => [],
    prepare: async (page, { file }, { twice }) => {
      await button(await chosenFile(page, file), "Delete").click();
      return clicking(button(page.getByRole("dialog"), "Delete"), twice);
    },
  },
  "pause-print": {
    does: "change",
    isAdministrators: true,
    weight: 40,
    where: ({ printer }) => onPrinter(printer),
    asks: ({ printer }) => ({ do: "control-print", printer, control: "pause" }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, _step, { twice }) => clicking(command(page, "Pause"), twice),
  },
  "resume-print": {
    does: "change",
    isAdministrators: true,
    weight: 40,
    where: ({ printer }) => onPrinter(printer),
    asks: ({ printer }) => ({ do: "control-print", printer, control: "resume" }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, _step, { twice }) => clicking(command(page, "Resume"), twice),
  },
  "cancel-print": {
    does: "change",
    isAdministrators: true,
    weight: 30,
    where: ({ printer }) => onPrinter(printer),
    asks: ({ printer }) => ({ do: "control-print", printer, control: "cancel" }),
    changes: ({ printer }) => pagesOf(printer),
    prepare: async (page, _step, { twice }) => {
      await command(page, "Cancel").click();
      return clicking(button(page.getByRole("dialog"), "Cancel print"), twice);
    },
    byColleague: async (desk, { printer }) =>
      void (await desk.call("POST", `printers/${printerId(desk, printer)}/cancel`)),
  },
  "drain-printer": {
    does: "change",
    isAdministrators: true,
    weight: 3,
    where: onPrinters,
    leaves: () => ({ page: "maintenance" }),
    asks: ({ printer }) => ({ do: "drain-printer", printer, on: true }),
    changes: () => [onPrinters()],
    prepare: (page, { printer }, { twice }) => route(page, printer, "Stop new jobs", twice),
  },
  "undrain-printer": {
    does: "change",
    isAdministrators: true,
    weight: 8,
    where: onPrinters,
    leaves: () => ({ page: "maintenance" }),
    asks: ({ printer }) => ({ do: "drain-printer", printer, on: false }),
    changes: () => [onPrinters()],
    prepare: (page, { printer }, { twice }) => route(page, printer, "Take new jobs", twice),
  },
};

/** How the file of a Model can be sent to a printer now. */
export function sendable(world: World, name: string): PrintingStep[] {
  const { workshop } = world;
  if (!workshop) return [];
  return queueable(world, name, 0)
    .filter(({ printer }) => isCalm(workshop, printer))
    .flatMap(({ model, file, printer }) => {
      const { does, line } = machineOf(workshop, printer);
      const upload = { act: "send-file" as const, model, file, printer };
      if (line === "mute" && does !== "ready") return [upload];
      return [upload, { act: "send-print" as const, model, file, printer }];
    });
}

/** The files that a printer got from PrintStash and still holds. */
export function heldBy({ machines, prints }: Workshop, printer: string): Artifact[] {
  const held = new Map<string, Artifact>();
  for (const { command: order, sha256 } of machines.find(({ name }) => name === printer)
    ?.received ?? []) {
    const file = prints.find((print) => alike(print.file.sha256, sha256))?.file;
    if (order === "upload" && file) held.set(sha256, { name: file.name, sha256 });
    if (order === "delete") held.delete(sha256);
  }
  return [...held.values()];
}

/** What can be changed on the page of a printer. */
export function changesOfPrinter(workshop: Workshop, printer: string, tab: string): PrintingStep[] {
  if (!isCalm(workshop, printer)) return [];
  const { does, line } = machineOf(workshop, printer);
  if (tab === "status") {
    if (does === "printing")
      return [
        { act: "pause-print", printer },
        { act: "cancel-print", printer },
      ];
    return does === "paused"
      ? [
          { act: "resume-print", printer },
          { act: "cancel-print", printer },
        ]
      : [];
  }
  if (tab !== "files" || does === "error") return [];
  return heldBy(workshop, printer).flatMap((file) => {
    const begin = { act: "start-file" as const, file, printer };
    if (does === "ready") return [begin, { act: "delete-file" as const, file, printer }];
    return line === "mute" ? [] : [begin];
  });
}

/** What can be changed on the page of all printers. */
export const changesOfPrinters = ({ machines }: Workshop): PrintingStep[] =>
  machines.map(({ name, drained }) => ({
    act: drained ? ("undrain-printer" as const) : ("drain-printer" as const),
    printer: name,
  }));
