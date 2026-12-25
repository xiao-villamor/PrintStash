import type { Locator, Page } from "@playwright/test";
import type { Artifact } from "../../observer/world.ts";
import type { Desk, Press } from "../act.ts";
import { button, clicking, link } from "../controls.ts";
import { openTab } from "../library/page.ts";
import type { QueueView } from "./steps.ts";

/** Open one of the tabs of the page about all printers. */
export async function openPrinters(page: Page, tab: "Fleet" | "Queue" | "Maintenance") {
  const shown = page.getByRole("main").getByRole("tab", { name: tab, exact: true });
  if (!(await shown.isVisible())) await link(page, "Printers").click();
  await shown.click();
}

/** Show the prints that wait, those that run or those that ended. */
export async function showView(page: Page, view: QueueView): Promise<Locator> {
  const views = page.getByRole("main").getByRole("group", { name: "View", exact: true });
  await views.getByRole("button", { name: new RegExp(`^${view}\\b`) }).click();
  return page.getByRole("region", { name: `${view} print jobs`, exact: true });
}

/** Press a button in the first row of a view with this file and printer that has it. */
export async function pressInRow(
  page: Page,
  view: QueueView,
  { file, printer }: { file: string; printer: string },
  name: string | RegExp,
  twice: boolean,
): Promise<Press> {
  const region = await showView(page, view);
  const rows = region
    .locator(".queue-register-row")
    .filter({ hasText: file })
    .filter({ hasText: printer })
    .filter({ has: button(page, name) });
  return clicking(button(rows.first(), name), twice);
}

export const prepare = (page: Page) =>
  page.getByRole("dialog", { name: "Prepare print", exact: true });

/** Open the dialog that prints the only G-code file of a Model. */
export async function openPrepare(page: Page): Promise<Locator> {
  await openTab(page, "Print");
  await button(page, "Prepare print").click();
  return prepare(page);
}

/** Choose the printer that a print waits for. */
export async function choosePrinter(page: Page, dialog: Locator, printer: string) {
  await button(dialog, "Printer").click();
  await page.getByRole("option", { name: new RegExp(`^${printer}\\b`) }).click();
}

/** Choose one printer to send to, where several can be, and one may be chosen already. */
export async function chooseDestination(page: Page, dialog: Locator, printer: string) {
  await button(dialog, "Destination").click();
  const list = page.getByRole("dialog", { name: "Destination" });
  const options = list.getByRole("option");
  await options.first().waitFor();
  for (const option of await options.all()) {
    const isWanted = ((await option.textContent()) ?? "").trim().startsWith(printer);
    if (((await option.getAttribute("aria-selected")) === "true") !== isWanted)
      await option.click();
  }
  await button(list, "Done").click();
}

/** The identity of a printer for the colleague. */
export function printerId({ stored }: Desk, printer: string): number {
  const found = stored.workshop?.machines.find(({ name }) => name === printer);
  if (!found) throw new Error(`The colleague finds no printer ${printer}`);
  return found.id;
}

/** The identity of a print that waits, for the colleague. */
export function waitingId({ stored }: Desk, file: string, printer: string): number {
  const found = stored.workshop?.prints.find(
    (print) => print.state === "queued" && print.file.name === file && print.printer === printer,
  );
  if (!found) throw new Error(`The colleague finds no print of ${file}`);
  return found.id;
}

/** The identity of a file in the Library, for the colleague. */
export function fileId({ stored }: Desk, { sha256 }: Artifact): number {
  for (const { files, fileIds } of stored.models) {
    const at = files.findIndex((file) => file.sha256 === sha256);
    if (at >= 0) return fileIds[at];
  }
  throw new Error("The colleague finds no such file");
}
