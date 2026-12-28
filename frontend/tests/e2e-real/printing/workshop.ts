import { randomUUID } from "node:crypto";
import type { DerivativeRead, JobStatus, PrinterRead, PrintJobRead, SpoolmanStatus } from "@/types";
import { printerCommands, type Admin, type Installation } from "../harness/installation";
import type { Site } from "../installations/fixtures";
import type { Locator, Response } from "@playwright/test";
import { expect, type Page } from "../helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "../util";

export const OPERATOR: Admin = { username: "operator", password: "operator-password" };

/** What the emulator extrudes for any plate: 1200 mm of 1.75 mm PLA. */
export const PRINT_GRAMS = Math.PI * 0.0875 ** 2 * 120 * 1.24;

const UPLOAD = "POST /server/files/upload";
const START = "POST /printer/print/start?filename=";

/** The report faults of the emulator, by their command-line names. */
export type ReportFault = "late" | "repeated" | "out-of-order";

/** One G-code Revision and the exact bytes that a printer must receive for it. */
export type Plate = { name: string; modelId: number; fileId: number; bytes: Buffer };

/** An installation with one printer, seen as the operator, the API and the printer see it. */
export type Workshop = {
  installation: Installation;
  page: Page;
  printer: PrinterRead;
};

export async function read<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1/${path}`);
  expect(response.status(), path).toBe(200);
  return response.json();
}

/** Start an installation whose emulator takes `printer` arguments, and register it. */
export async function openWorkshop(
  site: Site,
  printer: string[],
  settings: Pick<Partial<PrinterRead>, "operator_release_required" | "provider_variant"> = {},
): Promise<Workshop> {
  const installation = await site.install("workshop", OPERATOR, {
    printer: [
      "--no-native-spoolman",
      `--moonraker-instance-id=${randomUUID().replaceAll("-", "")}`,
      "--announce-history-start",
      ...printer,
    ],
  });
  const page = await site.signIn(installation, OPERATOR);
  await collapseNavigationSidebar(page);
  const registered = await page.request.post("/api/v1/printers", {
    data: {
      name: "Bench printer",
      provider: "moonraker",
      moonraker_url: installation.emulator,
      ...settings,
    },
  });
  expect(registered.status(), await registered.text()).toBe(201);
  const workshop = { installation, page, printer: await registered.json() };
  await expect.poll(() => printerStatus(workshop), { timeout: 30_000 }).toBe("ready");
  return workshop;
}

export async function printerStatus({ page, printer }: Pick<Workshop, "page" | "printer">) {
  return (await read<PrinterRead>(page, `printers/${printer.id}`)).status;
}

/** Track the emulator's spool and let PrintStash write what each print used. */
export async function trackSpools({ installation, page, printer }: Workshop): Promise<void> {
  const current = await page.request.get("/api/v1/spoolman");
  for (const change of [
    { enabled: true, base_url: `${installation.emulator}/spoolman` },
    { write_enabled: true },
  ]) {
    const { etag } = (await page.request.get("/api/v1/spoolman")).headers();
    const saved = await page.request.put("/api/v1/spoolman", {
      headers: { "If-Match": etag ?? current.headers().etag ?? "" },
      data: change,
    });
    expect(saved.status(), await saved.text()).toBe(200);
  }
  const status = await read<SpoolmanStatus>(page, "spoolman");
  expect(status).toMatchObject({ enabled: true, write_enabled: true });
  await read(page, `spoolman/printers/${printer.id}/ownership`);
}

/**
 * Import a sliced plate of `grams` as the recommended Revision of a new Model, and wait
 * until its G-code was read. A print that reserves a spool before that goes on hold,
 * because nobody knows yet how much it needs. `moves` is what a camera sees printed.
 */
export async function importPlate(
  page: Page,
  name: string,
  grams = 6.8,
  moves = "",
): Promise<Plate> {
  const header = gcodeFor(name).replace("[g] = 6.8", `[g] = ${grams}`);
  const bytes = Buffer.from(`${header}\n${moves}`);
  const accepted = await page.request.post("/api/v1/ingest/orca", {
    multipart: {
      file: { name: `${name}.gcode`, mimeType: "text/plain", buffer: bytes },
      model_name: name,
      is_recommended: true,
    },
  });
  await completedJob(page, accepted);
  const { job_id } = await accepted.json();
  const { model_id, file_id } = await read<{ model_id: number; file_id: number }>(
    page,
    `jobs/${job_id}`,
  );
  await expect
    .poll(() => read<DerivativeRead[]>(page, `files/${file_id}/derivatives`))
    .toContainEqual(expect.objectContaining({ kind: "metadata", state: "ready" }));
  return { name, modelId: model_id, fileId: file_id, bytes };
}

export async function jobs({ page, printer }: Workshop): Promise<PrintJobRead[]> {
  return read(page, `printers/${printer.id}/jobs?limit=50`);
}

export async function job(workshop: Workshop, id: number): Promise<PrintJobRead> {
  const found = (await jobs(workshop)).find((row) => row.id === id);
  if (!found) throw new Error(`Missing job ${id}`);
  return found;
}

/** Every change the printer was asked for, without the inventory it also hosts. */
export function commands({ installation }: Workshop): string[] {
  return printerCommands(installation.home).filter((line) => !line.includes("/spoolman/"));
}

export function starts(workshop: Workshop): string[] {
  return commands(workshop)
    .filter((line) => line.startsWith(START))
    .map((line) => decodeURIComponent(line.slice(START.length).replaceAll("+", " ")));
}

/** The commands of a print that was sent once per given remote filename. */
export function sent(...files: string[]): string[] {
  return files.flatMap((file) => [UPLOAD, START + encodeURIComponent(file)]);
}

export async function printerBytes({ installation }: Workshop, file: string): Promise<Buffer> {
  const response = await fetch(
    `${installation.emulator}/server/files/gcodes/${encodeURIComponent(file)}`,
  );
  expect(response.status, file).toBe(200);
  return Buffer.from(await response.arrayBuffer());
}

export async function printing({ installation }: Workshop) {
  const response = await fetch(`${installation.emulator}/printer/objects/query?print_stats`);
  const { result } = await response.json();
  const { state, filename }: { state: string; filename: string } = result.status.print_stats;
  return { state, filename };
}

/** What the inventory took from a spool, and in how many deductions. */
export async function spool({ installation }: Workshop, id = 1) {
  const response = await fetch(`${installation.emulator}/spoolman/api/v1/spool/${id}`);
  const { used_weight }: { used_weight: number } = await response.json();
  const use = `PUT /spoolman/api/v1/spool/${id}/use`;
  const uses = printerCommands(installation.home).filter((line) => line === use).length;
  return { used_weight, uses };
}

export async function openQueue(page: Page, view: "Active" | "Recent" | "Queued") {
  await page.goto("/printers?tab=queue");
  await page.getByRole("button", { name: view, exact: true }).click();
}

/** Open a Model's print dialog, ready to add its chosen Revision to the printer's queue. */
export async function preparePrint({ page, printer }: Workshop, plate: Plate): Promise<Locator> {
  await page.goto(`/models/${plate.modelId}`);
  await page.getByRole("tab", { name: /^Print/ }).click();
  await page.getByRole("button", { name: "Prepare print", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
  await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
  await dialog.getByRole("button", { name: "Printer", exact: true }).click();
  await page.getByRole("option", { name: new RegExp(`^${printer.name}\\b`) }).click();
  return dialog;
}

export async function chooseSpool(page: Page, dialog: Locator, id = 1): Promise<void> {
  await dialog.getByRole("button", { name: "Spool", exact: true }).click();
  await page.getByRole("option", { name: new RegExp(`^#${id} · Mock PLA Black`) }).click();
}

/** Press the dialog's own button and return what the queue answered. */
export async function addToQueue(page: Page, dialog: Locator): Promise<Response> {
  const answered = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/fleet/queue" &&
      response.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();
  return answered;
}

/** Prepare a print on the Model page and add it to the printer's queue. */
export async function queuePlate(
  workshop: Workshop,
  plate: Plate,
  { spool: tracked = false } = {},
): Promise<PrintJobRead> {
  const dialog = await preparePrint(workshop, plate);
  if (tracked) await chooseSpool(workshop.page, dialog);
  const receipt = await addToQueue(workshop.page, dialog);
  expect(receipt.status(), await receipt.text()).toBe(201);
  await expect(dialog).toHaveCount(0);
  return receipt.json();
}

/** Queue a print straight through the API, as another client of the installation would. */
export async function enqueue(
  { page, printer }: Workshop,
  plate: Plate,
  spool: { spool_id?: number; spool_filament_id?: number; spool_selection_target?: string } = {},
): Promise<PrintJobRead> {
  const added = await page.request.post("/api/v1/fleet/queue", {
    data: { printer_id: printer.id, file_id: plate.fileId, strategy: "manual", ...spool },
  });
  expect(added.status(), await added.text()).toBe(201);
  return added.json();
}

const instant = (utc: string) => Date.parse(`${utc.replace(/(Z|\+00:00)$/, "")}Z`);

/**
 * Queue a print and wait for a dispatch pass that began afterwards, so the printer had its
 * chance to receive it. A pass that finds nothing to start parks the next one for 30 s.
 */
export async function enqueueUntilConsidered(
  workshop: Workshop,
  plate: Plate,
): Promise<PrintJobRead> {
  const added = await enqueue(workshop, plate);
  const considered = async () => {
    const passes = await read<JobStatus[]>(
      workshop.page,
      "jobs?include_system=true&kind=printing.dispatch&terminal_limit=100",
    );
    return passes.some(
      ({ state, started_at }) =>
        state === "completed" &&
        started_at !== null &&
        instant(started_at) >= instant(added.created_at),
    );
  };
  await expect.poll(considered, { timeout: 60_000 }).toBe(true);
  return added;
}

/** The row of a print in the Recent list, freshly loaded. */
export async function recentRow({ page }: Workshop, { id }: PrintJobRead): Promise<Locator> {
  await openQueue(page, "Recent");
  const row = page
    .getByRole("region", { name: "Recent print jobs" })
    .locator(".queue-register-row")
    .filter({ hasText: `#${id} ` });
  await expect(row).toHaveCount(1);
  return row;
}

type Reservations = {
  spools: { spool_id: number; pending_g: string }[];
  accounting: { job_id: number }[];
};

/** Grams still promised to queued or unsettled prints, and what waits for a review. */
export async function reservations({ page }: Workshop) {
  const { spools, accounting } = await read<Reservations>(page, "spoolman/reservations/queue");
  return {
    pending: Object.fromEntries(spools.map((row) => [row.spool_id, Number(row.pending_g)])),
    review: accounting.map((row) => row.job_id),
  };
}

/** Keep new prints away from the printer while a queue is prepared, or let them through. */
export async function drain({ page, printer }: Workshop, drain_mode: boolean): Promise<void> {
  const saved = await page.request.patch(`/api/v1/fleet/printers/${printer.id}/routing`, {
    data: { drain_mode },
  });
  expect(saved.status(), await saved.text()).toBe(200);
}
