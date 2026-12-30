/** Printer inventory and history through the real backend and a loopback Moonraker emulator. */
import { once } from "node:events";
import { createServer, request as httpRequest } from "node:http";
import { connect, type Socket } from "node:net";
import type { PrinterFileRead, PrinterRead, PrintJobRead } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, gcodeFor } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

test.describe("printer Files and Jobs", () => {
  test("protects the confirmed file selection", { tag: "@pr-smoke" }, async ({ page }) => {
    let inventory = [{ path: "confirmed.gcode", size: 15 }];
    const deletes: string[] = [];
    const printer = createServer((request, response) => {
      if (request.method === "DELETE") {
        deletes.push(request.url ?? "");
        response.writeHead(404).end();
        return;
      }
      if (request.url !== "/server/files/list?root=gcodes") {
        const { method, headers } = request;
        const answer = httpRequest(new URL(request.url ?? "/", emulator), { method, headers });
        answer.on("response", (reply) => {
          response.writeHead(reply.statusCode ?? 502, reply.headers);
          reply.pipe(response);
        });
        answer.on("error", () => response.destroy());
        request.pipe(answer);
        return;
      }
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify({ result: inventory }));
    });
    // Its status is the emulator's, so the printer stays online however long the test takes.
    const live = new Set<Socket>();
    printer.on("upgrade", (request, socket: Socket, head) => {
      const { hostname, port } = new URL(emulator);
      const upstream = connect(Number(port), hostname);
      const sent = request.rawHeaders.flatMap((name, index, all) =>
        index % 2 === 0 ? [`${name}: ${all[index + 1]}`] : [],
      );
      upstream.write([`GET ${request.url} HTTP/1.1`, ...sent, "", ""].join("\r\n"));
      upstream.write(head);
      for (const end of [socket, upstream]) {
        live.add(end);
        end.on("error", () => end.destroy());
      }
      socket.pipe(upstream).pipe(socket);
    });
    printer.listen(0, "127.0.0.1");
    await once(printer, "listening");
    let api: string | undefined;
    try {
      const address = printer.address();
      if (!(address instanceof Object)) throw new Error("Missing printer port");
      const registered = await page.request.post("/api/v1/printers", {
        data: {
          name: `Inventory ${Date.now()}`,
          provider: "moonraker",
          moonraker_url: `http://127.0.0.1:${address.port}`,
        },
      });
      expect(registered.status()).toBe(201);
      const { id }: PrinterRead = await registered.json();
      api = `/api/v1/printers/${id}`;
      const syncPath = `${api}/files/sync`;
      const initial = await page.request.post(syncPath);
      expect(initial.status()).toBe(200);
      const [confirmed] = await initial.json();

      function readInventory() {
        return page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === `${api}/files` &&
            response.request().method() === "GET",
        );
      }

      const [opened] = await Promise.all([readInventory(), page.goto(`/printers/${id}?tab=files`)]);
      expect(opened.status()).toBe(200);
      expect(await opened.json()).toEqual([confirmed]);
      await collapseNavigationSidebar(page);
      const files = page.getByRole("table", { name: "Printer files" });
      const previous = files.getByRole("row", { name: /confirmed\.gcode/ });
      const replacement = files.getByRole("row", { name: /replacement\.gcode/ });
      await expect(previous).toBeVisible();

      async function sync() {
        const receipt = page.waitForResponse(
          (response) => response.url().endsWith(syncPath) && response.request().method() === "POST",
        );
        await page.getByRole("button", { name: "Sync printer files" }).click();
        return receipt;
      }
      inventory = [
        { path: "replacement.gcode", size: 21 },
        { path: "/replacement.gcode", size: 42 },
      ];
      const rejected = await sync();
      expect(rejected.status()).toBe(502);
      expect((await rejected.json()).detail).toBe("provider_invalid_response");
      await expect(
        page.getByText("The provider sent an invalid response.", { exact: false }),
      ).toBeVisible();
      await expect(previous).toBeVisible();
      await expect(replacement).toHaveCount(0);
      const [reloaded] = await Promise.all([readInventory(), page.reload()]);
      expect(reloaded.status()).toBe(200);
      expect(await reloaded.json()).toEqual([confirmed]);
      await expect(previous).toBeVisible();
      await expect(replacement).toHaveCount(0);
      const stored = await page.request.get(`${api}/files`);
      expect(stored.status()).toBe(200);
      expect((await stored.json()).map((file: PrinterFileRead) => file.id)).toEqual([confirmed.id]);

      await expect(previous.getByRole("button", { name: "confirmed.gcode" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      const inspector = page.getByRole("complementary", { name: "Selected file" });
      await inspector.getByRole("button", { name: "Delete", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Delete printer file?" });
      await expect(dialog.getByText("confirmed.gcode", { exact: false })).toBeVisible();

      inventory = [];
      expect((await page.request.post(syncPath)).status()).toBe(200);
      inventory = [{ path: "replacement.gcode", size: 42 }];
      const refreshed = await page.request.post(syncPath);
      expect(refreshed.status()).toBe(200);
      const [current] = await refreshed.json();
      expect(current.delete_etag).not.toBe(confirmed.delete_etag);
      const deletion = page.waitForResponse(
        (response) =>
          response.url().endsWith(`${api}/files/${confirmed.id}`) &&
          response.request().method() === "DELETE",
      );
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();
      const refused = await deletion;
      expect(refused.request().headers()["if-match"]).toBe(confirmed.delete_etag);
      expect(refused.status()).toBe(current.id === confirmed.id ? 412 : 404);
      expect(deletes).toEqual([]);
      expect(await (await page.request.get(`${api}/files`)).json()).toEqual([current]);

      expect((await sync()).status()).toBe(200);
      await expect(replacement).toBeVisible();
      await expect(previous).toHaveCount(0);
    } finally {
      try {
        if (api) await page.request.delete(api);
      } finally {
        printer.closeAllConnections();
        for (const socket of live) socket.destroy();
        await new Promise<void>((resolve) => printer.close(() => resolve()));
      }
    }
  });

  test("follows a file from its printer folder into print history", async ({
    page,
    request,
  }, testInfo) => {
    const suffix = Date.now();
    const modelName = `Thermal coupon ${suffix}`;
    const deep = `Calibration/Bed/${suffix}`;
    const external = `${deep}/bed-square.gcode`;
    const disposable = `${deep}/spare-square.gcode`;
    const modelUpload = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `thermal-coupon-${suffix}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(modelName)),
        },
        model_name: modelName,
      },
    });
    expect(modelUpload.status(), await modelUpload.text()).toBe(202);
    const { job_id: ingestJob } = await modelUpload.json();
    const ingestPath = `/api/v1/jobs/${ingestJob}`;
    await expect
      .poll(async () => (await (await page.request.get(ingestPath)).json()).state)
      .toBe("completed");
    const { model_id: modelId, file_id: fileId } = await (
      await page.request.get(ingestPath)
    ).json();
    const registered = await page.request.post("/api/v1/printers", {
      data: { name: `Review Klipper ${suffix}`, provider: "moonraker", moonraker_url: emulator },
    });
    expect(registered.status()).toBe(201);
    const printer: PrinterRead = await registered.json();
    const api = `/api/v1/printers/${printer.id}`;
    const route = `/printers/${printer.id}`;
    async function history(): Promise<PrintJobRead[]> {
      const response = await page.request.get(`${api}/jobs`);
      expect(response.ok()).toBe(true);
      return response.json();
    }
    async function waitForJob(id: number, state: PrintJobRead["state"]) {
      await expect
        .poll(async () => (await history()).find((job) => job.id === id)?.state, {
          timeout: 30_000,
        })
        .toBe(state);
    }
    try {
      // ── Seed a matched Revision and real remote paths ──
      const upload = await page.request.post(`${api}/send`, {
        data: { file_id: fileId, start_print: false },
      });
      expect(upload.status()).toBe(200);
      const uploadOnly: PrintJobRead = await upload.json();
      for (const path of [external, disposable]) {
        const sent = await request.post(`${emulator}/server/files/upload`, {
          multipart: {
            file: { name: path, mimeType: "text/plain", buffer: Buffer.from(gcodeFor(path)) },
          },
        });
        expect(sent.ok()).toBe(true);
        expect((await sent.json()).item.path).toBe(path);
      }

      // ── Browse deeper folders, search, then remove an actual remote file ──
      await page.goto(`${route}?tab=files`);
      await collapseNavigationSidebar(page);
      const files = page.getByRole("table", { name: "Printer files" });
      const folders = page.getByRole("navigation", { name: "Folders" });
      const path = page.getByRole("navigation", { name: "Printer file path" });
      const fileInspector = page.getByRole("complementary", { name: "Selected file" });
      async function startSelectedFile(): Promise<PrintJobRead> {
        const started = page.waitForResponse(
          (response) =>
            response.url().endsWith(`${api}/start`) && response.request().method() === "POST",
        );
        await fileInspector.getByRole("button", { name: "Start", exact: true }).click();
        const receipt = await started;
        expect(receipt.ok()).toBe(true);
        return receipt.json();
      }
      await expect(files.getByRole("columnheader")).toHaveText([
        "Name",
        "Size",
        "Library",
        "Last seen",
      ]);
      await expect(fileInspector.getByRole("link", { name: "Open Model" })).toHaveAttribute(
        "href",
        `/models/${modelId}`,
      );
      const explorer = page.getByRole("region", { name: "Printer files" });
      const unusedWidth = await explorer.evaluate((element) => {
        const container = element.parentElement;
        if (!container) throw new Error("The explorer must have a container");
        return container.clientWidth - element.getBoundingClientRect().width;
      });
      expect(unusedWidth).toBeLessThanOrEqual(1);
      const originalFilename = fileInspector.getByText("Original filename", { exact: true });
      await expect(originalFilename).toBeVisible();
      const [label, value] = await fileInspector
        .locator("dl > div")
        .first()
        .locator("dt, dd")
        .all();
      const [labelBox, valueBox] = await Promise.all([label.boundingBox(), value.boundingBox()]);
      if (!labelBox || !valueBox) throw new Error("File facts must be visible");
      expect(valueBox.x - labelBox.x - labelBox.width).toBeLessThanOrEqual(16);
      const syncReceipt = page.waitForResponse(
        (response) =>
          response.url().endsWith(`${api}/files/sync`) && response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Sync printer files" }).click();
      expect((await syncReceipt).ok()).toBe(true);
      await expect(folders.getByRole("button", { name: "Calibration" })).toBeVisible();
      await files
        .getByRole("row", { name: new RegExp(modelName) })
        .getByRole("cell")
        .last()
        .click();
      await page.screenshot({ path: testInfo.outputPath("files-root.png") });

      // ── Follow the matched Model from Files into the running dashboard ──
      const completed = await startSelectedFile();
      expect(completed.file_id).toBe(fileId);
      expect((await request.post(`${emulator}/printer/print/pause`)).ok()).toBe(true);
      await expect(page).toHaveURL(new RegExp(`${route}$`));
      const dashboard = page.getByRole("region", { name: "Current job" });
      await expect(dashboard.getByText(modelName, { exact: true })).toBeVisible();
      await expect(dashboard.getByText(completed.remote_filename, { exact: true })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("dashboard-managed.png") });
      expect((await request.post(`${emulator}/printer/print/resume`)).ok()).toBe(true);
      await waitForJob(completed.id, "completed");
      await page.getByRole("tab", { name: "Files", exact: true }).click();

      await folders.getByRole("button", { name: "Calibration" }).press("Enter");
      await folders.getByRole("button", { name: "Bed" }).click();
      await folders.getByRole("button", { name: String(suffix) }).click();
      await expect(path).toHaveText(`gcodesCalibrationBed${suffix}`);
      await files.getByRole("button", { name: "spare-square.gcode" }).press("Enter");
      await expect(fileInspector.getByText(disposable, { exact: true })).toBeVisible();
      await expect(fileInspector.getByRole("link", { name: "Open Model" })).toHaveCount(0);
      await page.screenshot({ path: testInfo.outputPath("files-deep.png") });

      const search = page.getByRole("searchbox", { name: "Search files" });
      await search.fill(modelName.toUpperCase());
      await expect(search).toBeFocused();
      await expect(files.getByRole("button", { name: modelName })).toBeVisible();
      await expect(files.getByRole("button", { name: "bed-square.gcode" })).toHaveCount(0);
      await search.clear();
      await files.getByRole("button", { name: "spare-square.gcode" }).click();
      await fileInspector.getByRole("button", { name: "Delete", exact: true }).click();
      const confirm = page.getByRole("dialog", { name: "Delete printer file?" });
      await expect(confirm.getByText(disposable, { exact: false })).toBeVisible();
      const deleted = page.waitForResponse(
        (response) =>
          response.url().includes(`${api}/files/`) && response.request().method() === "DELETE",
      );
      await confirm.getByRole("button", { name: "Delete", exact: true }).click();
      expect((await deleted).ok()).toBe(true);
      await expect(files.getByRole("button", { name: "spare-square.gcode" })).toHaveCount(0);
      const liveInventory = await request.get(`${emulator}/server/files/list`);
      expect(
        (await liveInventory.json()).result.map((entry: { path: string }) => entry.path),
      ).not.toContain(disposable);

      // ── Start the selected nested file through the ordinary action ──
      await files.getByRole("button", { name: "bed-square.gcode" }).click();
      await expect(fileInspector.getByText(external, { exact: true })).toBeVisible();
      const startedJob = await startSelectedFile();
      expect(startedJob.remote_filename).toBe(external);
      expect((await request.post(`${emulator}/printer/print/pause`)).ok()).toBe(true);
      await expect(page).toHaveURL(new RegExp(`${route}$`));
      await expect(dashboard.getByText(external, { exact: true })).toBeVisible();
      expect((await request.post(`${emulator}/printer/print/cancel`)).ok()).toBe(true);
      await waitForJob(startedJob.id, "cancelled");

      // ── Compare actual runs and recover the original queue workflow ──
      await page.goto(`${route}?tab=jobs`);
      const jobs = page.getByRole("table", { name: "Print history" });
      const run = page.getByRole("complementary", { name: "Selected run" });
      const outcomes = page.getByRole("combobox", { name: "Outcome" });
      const jobRow = (id: number) =>
        jobs.getByRole("row").filter({
          has: page.getByText(new RegExp(`^Run #${id}(?: ·|$)`)),
        });
      await expect(jobs.getByRole("columnheader")).toHaveText([
        "Print",
        "Outcome",
        "Finished",
        "Duration",
      ]);
      await expect(jobRow(startedJob.id)).toContainText("Cancelled");
      await expect(
        jobRow(startedJob.id).getByRole("button", { name: "bed-square.gcode" }),
      ).toBeVisible();
      await expect(jobRow(uploadOnly.id).getByRole("cell").last()).toHaveText("—");
      await expect(jobRow(completed.id).getByRole("cell").last()).not.toHaveText("—");
      const noStart = "No print start recorded";
      const transferOutcome = jobRow(uploadOnly.id).getByRole("cell", {
        name: `Completed ${noStart}`,
        exact: true,
      });
      await expect(transferOutcome).toBeVisible();
      await expect(
        jobRow(uploadOnly.id).getByRole("button", { name: modelName }),
      ).toHaveAccessibleDescription(new RegExp(`Completed ${noStart}$`));
      await transferOutcome.click();
      await expect(run.getByText(noStart, { exact: true })).toBeVisible();
      await expect(run.getByRole("button", { name: "Queue again" })).toHaveCount(0);
      await page.screenshot({ path: testInfo.outputPath("jobs-no-start.png") });
      await jobRow(completed.id).getByRole("cell", { name: "Completed", exact: true }).click();
      await expect(run.getByText(noStart, { exact: true })).toHaveCount(0);
      await expect(jobRow(completed.id).getByRole("button", { name: modelName })).toBeFocused();
      await expect(run.getByRole("button", { name: "Queue again" })).toBeEnabled();
      await expect(run.getByRole("link", { name: "Open Model" })).toHaveAttribute(
        "href",
        `/models/${modelId}`,
      );
      await page.screenshot({ path: testInfo.outputPath("jobs-mixed.png") });

      await outcomes.selectOption("cancelled");
      await expect(jobRow(completed.id)).toHaveCount(0);
      await expect(jobRow(startedJob.id)).toBeVisible();
      await expect(run.getByRole("button", { name: "Queue again" })).toHaveCount(0);
      await run.getByRole("button", { name: "Evidence", exact: true }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(run.getByRole("button", { name: "Evidence", exact: true })).toBeFocused();
      await outcomes.selectOption("");
      await page.getByRole("searchbox", { name: "Search runs" }).fill(modelName);
      await expect(jobRow(startedJob.id)).toHaveCount(0);
      await expect(jobRow(completed.id)).toBeVisible();
      await page.reload();
      await expect(jobRow(startedJob.id)).toBeVisible();
    } finally {
      for (const path of [external, disposable]) {
        await request.delete(`${emulator}/server/files/gcodes/${path}`);
      }
      await page.request.delete(api);
      await page.request.delete(`/api/v1/models/${modelId}`);
    }
  });
});
