/** A live Library refresh must not redirect an inspector upload to the recommended Revision. */
import type { APIRequestContext, Locator } from "@playwright/test";
import type { ModelRead, PrinterRead, PrintJobRead } from "@/types";
import { expect, test as realTest } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor, modelCard } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;

async function printerFiles(request: APIRequestContext, prefix: string) {
  const response = await request.get(`${emulator}/server/files/list`);
  expect(response.ok()).toBe(true);
  const { result }: { result: { path: string }[] } = await response.json();
  return result.map(({ path }) => path).filter((path) => path.startsWith(prefix));
}

type Inspector = {
  modelId: number;
  printer: PrinterRead;
  fileId: number;
  bytes: Buffer;
  name: string;
  dialog: Locator;
  sends: string[];
};

const test = realTest.extend<{ inspector: Inspector }>({
  inspector: async ({ page, request }, use) => {
    const name = `inspector-${Date.now()}`;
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
      const bytes = Buffer.from(gcodeFor(`${name}-B`));
      const added = await page.request.post(`/api/v1/models/${modelId}/gcode-revisions`, {
        multipart: {
          file: { name: `${name}-B.gcode`, mimeType: "text/plain", buffer: bytes },
          revision_label: "Candidate",
        },
      });
      expect(added.ok()).toBe(true);
      const model: ModelRead = await added.json();
      const second = model.files.find((file) => file.original_filename === `${name}-B.gcode`);
      if (!second) throw new Error("Missing inspector revision");
      await page.goto("/");
      await collapseNavigationSidebar(page);

      const sends: string[] = [];
      page.on("request", (req) => {
        const path = new URL(req.url()).pathname;
        if (req.method() === "POST" && /^\/api\/v1\/printers\/\d+\/(send|start)$/.test(path)) {
          sends.push(path);
        }
      });
      await modelCard(page, name).click();
      const drawer = page.locator("#model-drawer");
      await expect(drawer.getByRole("combobox", { name: "Choose G-code revision" })).toHaveValue(
        String(initial.file_id),
      );
      await drawer
        .getByRole("combobox", { name: "Printer for printing and logging" })
        .selectOption(String(printer.id));
      await drawer.getByRole("button", { name: "Send to printer", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: /^Send Rev \d+ to printer$/ });
      const revision = dialog.getByRole("button", { name: "Revision", exact: true });
      await expect(revision).toContainText("Rev 1 · Recommended");
      await revision.click();
      await page
        .getByRole("listbox", { name: "Revision" })
        .getByRole("option", { name: /^Rev 2 · Candidate/ })
        .click();
      await expect(revision).toContainText("Rev 2 · Candidate");
      await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(printer.name);
      expect(sends).toHaveLength(0);
      await use({ modelId, printer, fileId: second.id, bytes, name, dialog, sends });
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
  },
});

test.describe("Library inspector delivery", () => {
  test(
    "uploads the chosen revision once after a live inspector refresh",
    { tag: "@pr-smoke" },
    async ({ page, request, inspector }) => {
      const { modelId, printer, fileId, bytes, dialog, sends, name } = inspector;
      // Revision edits don't push a new Model snapshot. Reconnect after the detail's
      // freshness window so the browser revalidates it without closing the draft.
      const changed = await page.request.patch(
        `/api/v1/models/${modelId}/files/${fileId}/revision`,
        {
          data: { revision_label: "Reviewed" },
        },
      );
      expect(changed.ok()).toBe(true);
      await page.clock.setFixedTime(new Date(Date.now() + 90_000));
      const refreshed = page.waitForResponse(
        (response) =>
          response.request().method() === "GET" &&
          new URL(response.url()).pathname === `/api/v1/models/${modelId}`,
      );
      await page.context().setOffline(true);
      await page.context().setOffline(false);
      const read = await refreshed;
      expect(read.status()).toBe(200);
      const detail: ModelRead = await read.json();
      expect(detail.files.find((file) => file.id === fileId)?.revision_label).toBe("Reviewed");
      await expect(dialog.getByRole("button", { name: "Revision", exact: true })).toContainText(
        "Rev 2 · Reviewed",
      );
      await expect(dialog.getByRole("button", { name: "Destination" })).toContainText(printer.name);
      await expect(
        dialog.getByRole("checkbox", { name: "Start print immediately" }),
      ).not.toBeChecked();
      expect(sends).toHaveLength(0);

      const target = `/api/v1/printers/${printer.id}/send`;
      const sent = page.waitForResponse(
        (response) =>
          response.request().method() === "POST" && new URL(response.url()).pathname === target,
      );
      await dialog.getByRole("button", { name: "Send to printer", exact: true }).click();
      const response = await sent;
      expect(response.status(), await response.text()).toBe(200);
      expect(response.request().postDataJSON()).toMatchObject({
        file_id: fileId,
        start_print: false,
      });
      const receipt: PrintJobRead = await response.json();
      expect(receipt).toMatchObject({
        model_id: modelId,
        printer_id: printer.id,
        file_id: fileId,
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
      const firmware = await request.get(`${emulator}/printer/objects/query?print_stats=filename`);
      expect(firmware.ok()).toBe(true);
      const { filename } = (await firmware.json()).result.status.print_stats;
      expect(filename).toEqual(expect.any(String));
      expect(filename).not.toBe(receipt.remote_filename);
      const jobs = await page.request.get(`/api/v1/models/${modelId}/print-jobs`);
      expect(await jobs.json()).toMatchObject([
        { id: receipt.id, file_id: fileId, printer_id: printer.id },
      ]);
      expect(sends).toEqual([target]);
    },
  );

  test("cancels the chosen revision without sending", async ({ page, request, inspector }) => {
    const { dialog, sends, name, modelId } = inspector;
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(
      page.locator("#model-drawer").getByRole("button", { name: "Send to printer" }),
    ).toBeVisible();
    const jobs = await page.request.get(`/api/v1/models/${modelId}/print-jobs`);
    expect(await jobs.json()).toEqual([]);
    expect(await printerFiles(request, name)).toEqual([]);
    expect(sends).toHaveLength(0);
  });
});
