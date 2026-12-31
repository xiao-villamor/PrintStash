import type { APIRequestContext, Locator, Page, Response } from "@playwright/test";
import type { FileRead, ModelRead, PrinterRead, PrintJobRead } from "@/types";
import { expect } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor, modelCard } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;

export async function printerFiles(request: APIRequestContext, prefix: string) {
  const response = await request.get(`${emulator}/server/files/list`);
  expect(response.ok()).toBe(true);
  const { result }: { result: { path: string }[] } = await response.json();
  return result.map(({ path }) => path).filter((path) => path.startsWith(prefix));
}

export async function printerFirmware(
  request: APIRequestContext,
): Promise<{ filename: string; state: string }> {
  const response = await request.get(`${emulator}/printer/objects/query?print_stats`);
  expect(response.ok()).toBe(true);
  const { filename, state } = (await response.json()).result.status.print_stats;
  return { filename, state };
}

export type InspectorModel = {
  name: string;
  modelId: number;
  fileId: number;
  printer: PrinterRead;
};

export async function withInspectorModel(
  page: Page,
  request: APIRequestContext,
  name: string,
  use: (model: InspectorModel) => Promise<void>,
) {
  const registered = await page.request.post("/api/v1/printers", {
    data: { name, provider: "moonraker", moonraker_url: emulator },
  });
  expect(registered.status()).toBe(201);
  const printer: PrinterRead = await registered.json();
  let modelId: number | undefined;
  try {
    const seed = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `${name}-A.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(name)),
        },
        model_name: name,
        is_recommended: true,
      },
    });
    await completedJob(page, seed);
    const job = await page.request.get(`/api/v1/jobs/${(await seed.json()).job_id}`);
    const initial: { model_id: number; file_id: number } = await job.json();
    modelId = initial.model_id;
    await use({ name, modelId, fileId: initial.file_id, printer });
  } finally {
    for (const path of await printerFiles(request, name)) {
      const removed = await request.delete(
        `${emulator}/server/files/gcodes/${encodeURIComponent(path)}`,
      );
      expect(removed.ok()).toBe(true);
    }
    expect((await page.request.delete(`/api/v1/printers/${printer.id}`)).ok()).toBe(true);
    if (modelId !== undefined) {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBe(true);
      expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBe(true);
    }
  }
}

export async function addRevision(
  page: Page,
  modelId: number,
  file: { name: string; mimeType: string; buffer: Buffer },
  options: { revision_label: string; is_recommended?: string },
): Promise<FileRead> {
  const added = await page.request.post(`/api/v1/models/${modelId}/gcode-revisions`, {
    multipart: { file, ...options },
  });
  expect(added.ok(), await added.text()).toBe(true);
  const model: ModelRead = await added.json();
  const revision = model.files.find((candidate) => candidate.original_filename === file.name);
  if (!revision) throw new Error("Missing inspector revision");
  return revision;
}

export function observeSends(page: Page): string[] {
  const sends: string[] = [];
  page.on("request", (req) => {
    const path = new URL(req.url()).pathname;
    if (req.method() === "POST" && /^\/api\/v1\/printers\/\d+\/(send|start)$/.test(path)) {
      sends.push(path);
    }
  });
  return sends;
}

export async function openInspector(page: Page, { name, fileId, printer }: InspectorModel) {
  await page.goto("/");
  await collapseNavigationSidebar(page);
  await modelCard(page, name).click();
  const drawer = page.locator("#model-drawer");
  await expect(drawer.getByRole("combobox", { name: "Choose G-code revision" })).toHaveValue(
    String(fileId),
  );
  await drawer
    .getByRole("combobox", { name: "Printer for printing and logging" })
    .selectOption(String(printer.id));
}

export async function openSendDialog(page: Page): Promise<Locator> {
  await page
    .locator("#model-drawer")
    .getByRole("button", { name: "Send to printer", exact: true })
    .click();
  const dialog = page.getByRole("dialog", { name: /^Send (Rev \d+ )?to printer$/ });
  await expect(dialog).toBeVisible();
  return dialog;
}

export function revisionPicker(dialog: Locator) {
  return dialog.getByRole("button", { name: "Revision", exact: true });
}

export async function chooseRevision(page: Page, dialog: Locator, name: RegExp) {
  await revisionPicker(dialog).click();
  await page.getByRole("listbox", { name: "Revision" }).getByRole("option", { name }).click();
}

export async function refreshInspector(
  page: Page,
  modelId: number,
  relabel: { fileId: number; label: string },
  reconnect: () => Promise<void>,
) {
  const changed = await page.request.patch(
    `/api/v1/models/${modelId}/files/${relabel.fileId}/revision`,
    { data: { revision_label: relabel.label } },
  );
  expect(changed.ok()).toBe(true);
  const now = await page.evaluate(() => Date.now());
  await page.clock.setFixedTime(new Date(now + 90_000));
  const refreshed = page.waitForResponse(
    (response) =>
      response.request().method() === "GET" &&
      new URL(response.url()).pathname === `/api/v1/models/${modelId}`,
  );
  await reconnect();
  const read = await refreshed;
  expect(read.status()).toBe(200);
  const detail: ModelRead = await read.json();
  expect(detail.files.find((file) => file.id === relabel.fileId)?.revision_label).toBe(
    relabel.label,
  );
}

export async function expectSingleDelivery(
  page: Page,
  request: APIRequestContext,
  response: Response,
  expected: InspectorModel & {
    dialog: Locator;
    sends: string[];
    plate: number | null;
    bytes: Buffer;
  },
) {
  const { modelId, fileId, printer, name, dialog, sends, plate, bytes } = expected;
  expect(response.status(), await response.text()).toBe(200);
  const payload = response.request().postDataJSON();
  expect(payload).toMatchObject({ file_id: fileId, start_print: false });
  expect(payload.plate_index ?? null).toBe(plate);
  const receipt: PrintJobRead = await response.json();
  expect(receipt).toMatchObject({
    model_id: modelId,
    printer_id: printer.id,
    file_id: fileId,
    plate_index: plate,
    state: "completed",
    started_at: null,
  });
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("Sent to 1 printer", { exact: true })).toBeVisible();

  expect(await printerFiles(request, name)).toEqual([receipt.remote_filename]);
  const file = await request.get(
    `${emulator}/server/files/gcodes/${encodeURIComponent(receipt.remote_filename)}`,
  );
  expect(file.ok()).toBe(true);
  expect(await file.body()).toEqual(bytes);
  expect((await printerFirmware(request)).filename).not.toBe(receipt.remote_filename);
  const jobs = await page.request.get(`/api/v1/models/${modelId}/print-jobs`);
  expect(await jobs.json()).toMatchObject([
    { id: receipt.id, file_id: fileId, printer_id: printer.id },
  ]);
  expect(sends).toEqual([`/api/v1/printers/${printer.id}/send`]);
}
