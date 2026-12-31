/**
 * Choosing a spool for a new print or a repeat, through the real backend.
 *
 * The Moonraker emulator reports the active Spoolman spool in its print
 * history. Activity and Queue again show its unverified number separately
 * from any explicit current inventory pick. The new attempt stores the
 * verified plan and the prior attempt keeps the historical report.
 */
import type {
  PrinterMaterialStateRead,
  PrinterRead,
  PrintJobRead,
  PrintJobSpoolsRead,
  SpoolmanStatus,
} from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;
const SPOOL_ID = 1;
const SPOOL_NAME = "Mock PLA Black";

test.describe("print spools", () => {
  test("persists a spool found by ID in Prepare print", async ({ page, request }) => {
    const suffix = Date.now();
    const modelName = `Spool picker coupon ${suffix}`;
    const accepted = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `spool-picker-${suffix}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(modelName)),
        },
        model_name: modelName,
      },
    });
    expect(accepted.status(), await accepted.text()).toBe(202);
    const { job_id: ingestId } = await accepted.json();
    await completedJob(page, accepted);
    const { model_id: modelId, file_id: fileId } = await (
      await page.request.get(`/api/v1/jobs/${ingestId}`)
    ).json();
    expect(Number.isInteger(modelId) && Number.isInteger(fileId)).toBe(true);
    const printerName = `Spool picker Klipper ${suffix}`;
    const original: SpoolmanStatus = await (await page.request.get("/api/v1/spoolman")).json();
    let printerId: number | undefined;
    let queuedJob: PrintJobRead | undefined;
    let dispatched = false;

    try {
      const connected = await page.request.put("/api/v1/spoolman", {
        data: { enabled: true, base_url: `${emulator}/spoolman` },
      });
      expect(connected.ok(), await connected.text()).toBe(true);
      const registered = await page.request.post("/api/v1/printers", {
        data: { name: printerName, provider: "moonraker", moonraker_url: emulator },
      });
      expect(registered.status(), await registered.text()).toBe(201);
      const printer: PrinterRead = await registered.json();
      printerId = printer.id;

      // ── Find the inventory row without submitting a job ──
      await page.goto(`/models/${modelId}`);
      await collapseNavigationSidebar(page);
      await page.getByRole("tab", { name: /^Print/ }).click();
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await dialog.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: new RegExp(`^${printerName}\\b`) }).click();
      const picker = dialog.getByRole("button", { name: "Spool", exact: true });
      await picker.click();
      const spoolDialog = page.getByRole("dialog", { name: "Spool", exact: true });
      await expect(spoolDialog).toBeVisible();
      const search = spoolDialog.getByRole("combobox", { name: "Search", exact: true });
      await search.fill(`#${SPOOL_ID}`);
      const options = spoolDialog.getByRole("listbox", { name: "Spool", exact: true });
      await expect(options.getByRole("option")).toHaveCount(1);
      await expect(options.getByRole("option")).toContainText(SPOOL_NAME);
      await search.press("Enter");
      await expect(picker).toContainText(SPOOL_NAME);
      await expect(picker).toBeFocused();

      const jobs: PrintJobRead[] = await (
        await page.request.get(`/api/v1/printers/${printer.id}/jobs`)
      ).json();
      expect(jobs.some((job) => job.file_id === fileId)).toBe(false);

      // ── The explicit commit preserves the selected catalog identity ──
      const queued = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/fleet/queue") && response.request().method() === "POST",
      );
      await dialog.getByRole("button", { name: "Add to queue", exact: true }).click();
      const receipt = await queued;
      expect(receipt.status(), await receipt.text()).toBe(201);
      const job: PrintJobRead = await receipt.json();
      queuedJob = job;
      const admission = receipt.request().postDataJSON();
      expect(admission).toMatchObject({
        spool_id: SPOOL_ID,
        spool_selection_target: expect.stringMatching(/^spoolman-target-/),
      });
      const readBack = await page.request.get(`/api/v1/fleet/queue/${job.id}/spools`);
      expect(readBack.ok(), await readBack.text()).toBe(true);
      expect(await readBack.json()).toMatchObject({
        selection_target: admission.spool_selection_target,
        planned: [{ tool_index: null, spool_id: SPOOL_ID, spool_name: SPOOL_NAME }],
      });
      await expect
        .poll(
          async () => {
            const response = await page.request.get(`/api/v1/printers/${printer.id}/jobs`);
            expect(response.ok(), await response.text()).toBe(true);
            const history: PrintJobRead[] = await response.json();
            return history.find((row) => row.id === job.id)?.state;
          },
          { timeout: 30_000 },
        )
        .toBe("completed");
      dispatched = true;
    } finally {
      let resetEmulator = dispatched;
      if (queuedJob && !dispatched && printerId !== undefined) {
        const cancelled = await page.request.post(`/api/v1/printers/${printerId}/cancel`, {
          params: { expected_job_id: queuedJob.id },
        });
        resetEmulator = cancelled.ok();
      }
      if (printerId !== undefined) await page.request.delete(`/api/v1/printers/${printerId}`);
      if (queuedJob && resetEmulator) {
        await request.post(`${emulator}/printer/gcode/script`, {
          params: { script: "SDCARD_RESET_FILE" },
        });
        await request.delete(
          `${emulator}/server/files/gcodes/${encodeURIComponent(queuedJob.remote_filename)}`,
        );
      }
      await page.request.put("/api/v1/spoolman", {
        data: { enabled: original.enabled, base_url: original.base_url ?? "" },
      });
      await page.request.delete(`/api/v1/models/${modelId}`);
    }
  });

  test("persists an explicit repeat choice beside a printer-reported number", async ({
    page,
    request,
  }, testInfo) => {
    const suffix = Date.now();
    const printerName = `Spool Klipper ${suffix}`;
    const modelName = `Spool coupon ${suffix}`;
    const filename = `spool-coupon-${suffix}.gcode`;
    const ingest = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: filename,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(modelName)),
        },
        model_name: modelName,
      },
    });
    expect(ingest.status(), await ingest.text()).toBe(202);
    const ingestPath = `/api/v1/jobs/${(await ingest.json()).job_id}`;
    await expect
      .poll(async () => (await (await page.request.get(ingestPath)).json()).state)
      .toBe("completed");
    const { model_id: modelId, file_id: fileId } = await (
      await page.request.get(ingestPath)
    ).json();
    let api: string | null = null;
    // Spoolman settings are deployment-wide: put back exactly what this found.
    const original: SpoolmanStatus = await (await page.request.get("/api/v1/spoolman")).json();
    const spoolman = await page.request.put("/api/v1/spoolman", {
      data: { enabled: true, base_url: `${emulator}/spoolman` },
    });
    expect(spoolman.ok(), await spoolman.text()).toBe(true);

    async function spoolsOf(jobId: number): Promise<PrintJobSpoolsRead> {
      const response = await page.request.get(`/api/v1/fleet/queue/${jobId}/spools`);
      expect(response.ok()).toBe(true);
      return response.json();
    }

    try {
      // ── Someone prints the revision at the printer with a spool active ──
      const active = await request.post(`${emulator}/server/spoolman/spool_id`, {
        data: { spool_id: SPOOL_ID },
      });
      expect(active.ok()).toBe(true);
      const uploaded = await request.post(`${emulator}/server/files/upload`, {
        multipart: {
          file: {
            name: filename,
            mimeType: "text/plain",
            buffer: Buffer.from(gcodeFor(modelName)),
          },
        },
      });
      expect(uploaded.ok()).toBe(true);
      const started = await request.post(`${emulator}/printer/print/start`, {
        params: { filename },
      });
      expect(started.ok()).toBe(true);
      // The emulator latches completion, and records its history, on a status read.
      await expect
        .poll(
          async () => {
            const query = await request.get(`${emulator}/printer/objects/query`, {
              params: { print_stats: "" },
            });
            return (await query.json()).result.status.print_stats.state;
          },
          { timeout: 30_000 },
        )
        .toBe("complete");
      // Clear the finished file, as an operator's end macro would, so the printer
      // shows no current print when it joins and only its history knows the run.
      const reset = await request.post(`${emulator}/printer/gcode/script`, {
        params: { script: "SDCARD_RESET_FILE" },
      });
      expect(reset.ok()).toBe(true);

      // ── The printer joins PrintStash after the run ──
      const registered = await page.request.post("/api/v1/printers", {
        data: { name: printerName, provider: "moonraker", moonraker_url: emulator },
      });
      expect(registered.status()).toBe(201);
      const printer: PrinterRead = await registered.json();
      api = `/api/v1/printers/${printer.id}`;

      await expect
        .poll(async () => {
          const response = await page.request.get(`${api}/material-state`);
          if (!response.ok()) return null;
          const setup: PrinterMaterialStateRead = await response.json();
          return setup.slots.find((slot) => slot.source === "moonraker_spoolman")
            ?.external_spool_id;
        })
        .toBe(SPOOL_ID);
      await page.goto(`/printers/${printer.id}`);
      await collapseNavigationSidebar(page);
      const filament = page.getByRole("region", { name: "Filament" });
      await expect(
        filament.getByText(`Moonraker reported Spoolman #${SPOOL_ID} (unverified)`),
      ).toBeVisible();
      await expect(filament.locator("time[datetime]")).toBeVisible();
      await expect(filament.getByText(SPOOL_NAME)).toHaveCount(0);

      // ── Importing the printer's history records the reported spool ──
      const imported = await page.request.post(
        `/api/v1/models/${modelId}/print-jobs/import-printer/${printer.id}`,
      );
      expect(imported.ok(), await imported.text()).toBe(true);
      const attempts: PrintJobRead[] = await (await page.request.get(`${api}/jobs`)).json();
      expect(attempts.map((job) => [job.file_id, job.source])).toEqual([
        [fileId, "printer_history"],
      ]);
      const [first] = attempts;
      if (!first) throw new Error("The import must record the run on the revision");
      const reported = [
        {
          provider: "spoolman",
          spool_id: SPOOL_ID,
          spool_name: null,
          spool_filament_id: null,
        },
      ];
      expect(await spoolsOf(first.id)).toEqual({ planned: [], reported });

      // ── Activity and Queue again show the unverified report ──
      await page.goto(`/models/${modelId}?tab=history`);
      await collapseNavigationSidebar(page);
      const prints = page.getByRole("list", { name: "Print history" }).getByRole("button");
      const attempt = page.getByRole("dialog", { name: new RegExp(` on ${printerName}$`) });
      await expect(prints).toHaveCount(1);
      await prints.click();
      await expect(attempt.getByRole("term")).toHaveText([
        "Printer-reported Spoolman numbers (unverified):",
      ]);
      await expect(attempt.getByRole("definition")).toHaveText([`#${SPOOL_ID}`]);
      await expect(attempt.getByRole("button", { name: "Queue again" })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("activity-reported-spool.png") });

      async function jobIds(): Promise<number[]> {
        const jobs: PrintJobRead[] = await (await page.request.get(`${api}/jobs`)).json();
        return jobs.map((job) => job.id);
      }
      const beforeDialog = await jobIds();
      await attempt.getByRole("button", { name: "Queue again" }).click();
      const dialog = page
        .getByRole("dialog")
        .filter({ has: page.getByRole("group", { name: "Spools" }) });
      const spools = dialog.getByRole("group", { name: "Spools" });
      const spoolChoice = spools.getByRole("button", { name: /^Spool/ });
      await expect(spoolChoice).toContainText("No spool");
      await expect(
        dialog.getByText(`Printer-reported Spoolman numbers (unverified): #${SPOOL_ID}`),
      ).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("queue-again-spools.png") });

      // Opening the dialog alone records nothing.
      expect(await jobIds()).toEqual(beforeDialog);
      await spoolChoice.click();
      await page.getByRole("option", { name: new RegExp(SPOOL_NAME) }).click();

      const queued = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/fleet/queue") && response.request().method() === "POST",
      );
      await dialog.getByRole("button", { name: "Add to queue" }).click();
      const receipt = await queued;
      expect(receipt.status(), await receipt.text()).toBe(201);
      const repeat: PrintJobRead = await receipt.json();
      await expect(dialog).toBeHidden();

      // ── The repeat is a new attempt with the confirmed plan ──
      expect(beforeDialog).not.toContain(repeat.id);
      expect(await spoolsOf(repeat.id)).toMatchObject({
        selection_target: expect.stringMatching(/^spoolman-target-/),
        planned: [
          { tool_index: null, spool_id: SPOOL_ID, spool_name: expect.stringContaining(SPOOL_NAME) },
        ],
      });
      expect(await spoolsOf(first.id)).toEqual({ planned: [], reported });
      await page.reload();
      await expect(prints).toHaveCount(2);
      await prints.first().click();
      await expect(attempt.getByText("Planned spools:")).toBeVisible();
      await expect(attempt.getByRole("definition")).toContainText(`(#${SPOOL_ID})`);
      await page.keyboard.press("Escape");
      await expect(attempt).toHaveCount(0);
      await prints.last().click();
      await expect(attempt.getByRole("term")).toHaveText([
        "Printer-reported Spoolman numbers (unverified):",
      ]);
    } finally {
      await request.post(`${emulator}/server/spoolman/spool_id`, { data: { spool_id: null } });
      await request.delete(`${emulator}/server/files/gcodes/${filename}`);
      await page.request.put("/api/v1/spoolman", {
        data: { enabled: original.enabled, base_url: original.base_url ?? "" },
      });
      if (api) await page.request.delete(api);
      await page.request.delete(`/api/v1/models/${modelId}`);
    }
  });
});
