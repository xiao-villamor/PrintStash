/** Reserve both plates against a real queue. A stock hold needs a separate operator release. */
import { once } from "node:events";
import { createServer } from "node:http";
import type { Locator } from "@playwright/test";
import { strToU8, zipSync } from "fflate";
import type { PrintJobRead, SpoolmanStatus } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "./util";

const printer = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;
const inventory = "/api/v1/spoolman";
const queue = "/api/v1/fleet/queue";

async function expectReadableDecision(copy: Locator) {
  const sizeInRem = await copy.evaluate(
    (node) =>
      Number.parseFloat(getComputedStyle(node).fontSize) /
      Number.parseFloat(getComputedStyle(document.documentElement).fontSize),
  );
  expect(sizeInRem).toBeGreaterThanOrEqual(0.875);
}

function platePair(name: string) {
  const members: Record<string, Uint8Array> = {};
  const plates = [1, 2].map((number) => {
    members[`Metadata/plate_${number}.gcode`] = strToU8(
      gcodeFor(`${name} - plate ${number}`).replace("[g] = 6.8", "[g] = 60"),
    );
    return `<plate><metadata key="index" value="${number}"/><object id="${number}"/>
      <filament id="1" type="PLA" color="#C34231" used_g="60"/></plate>`;
  });
  members["Metadata/project_settings.config"] = strToU8('{"filament_type":["PLA"]}');
  members["Metadata/slice_info.config"] = strToU8(`<config>${plates.join("")}</config>`);
  return Buffer.from(zipSync(members));
}

// Two smaller rolls can cover the shortage together but cannot run the plate.
async function inventoryFixture() {
  const writes: string[] = [];
  const rolls = [100, 30, 35, 75].map((remaining_weight, index) => ({
    id: index + 1,
    location: ["A01", "A02", "A03", "B04"][index],
    remaining_weight,
    filament: { id: 8, name: "Brick", material: "PLA", color_hex: "C34231" },
  }));
  const server = createServer((request, response) => {
    const path = request.url?.split("?")[0];
    if (request.method !== "GET") writes.push(`${request.method} ${path}`);
    response.setHeader("Content-Type", "application/json");
    if (path === "/api/v1/info") response.end(JSON.stringify({ version: "0.27.1" }));
    else if (path === "/api/v1/spool") response.end(JSON.stringify(rolls));
    else response.writeHead(404).end();
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node represents named pipes as strings. This fixture needs a TCP port.
  if (!address || typeof address === "string") throw new Error("Missing inventory address");
  return { origin: `http://127.0.0.1:${address.port}`, server, writes };
}

test.describe("Spool reservations", () => {
  test("holds the first short plate until its replacement is explicitly released", async ({
    page,
  }) => {
    const name = `Shelf pair ${Date.now()}`;
    const station = `Reservation station ${Date.now()}`;
    const prior = await page.request.get(inventory);
    expect(prior.ok(), await prior.text()).toBe(true);
    const original: SpoolmanStatus = await prior.json();
    const stock = await inventoryFixture();
    let modelId: number | undefined;
    let printerId: number | undefined;
    const queued: number[] = [];
    try {
      const connected = await page.request.put(inventory, {
        headers: { "If-Match": prior.headers().etag ?? "" },
        data: { enabled: true, base_url: stock.origin, write_enabled: false },
      });
      expect(connected.ok(), await connected.text()).toBe(true);
      const registered = await page.request.post("/api/v1/printers", {
        data: { name: station, provider: "moonraker", moonraker_url: printer },
      });
      expect(registered.status(), await registered.text()).toBe(201);
      const machine: { id: number } = await registered.json();
      printerId = machine.id;
      const drained = await page.request.patch(`/api/v1/fleet/printers/${printerId}/routing`, {
        data: { drain_mode: true },
      });
      expect(await drained.json()).toMatchObject({ drain_mode: true });

      const accepted = await page.request.post("/api/v1/ingest/model", {
        multipart: {
          file: { name: `${name}.gcode.3mf`, mimeType: "model/3mf", buffer: platePair(name) },
          model_name: name,
        },
      });
      expect(accepted.status(), await accepted.text()).toBe(202);
      const { job_id } = await accepted.json();
      await completedJob(page, accepted);
      const job = await page.request.get(`/api/v1/jobs/${job_id}`);
      const file: { model_id: number; file_id: number } = await job.json();
      modelId = file.model_id;
      // Ingest and per-tool weight publication finish in separate Jobs.
      await expect
        .poll(
          async () => {
            const plates = await page.request.get(`/api/v1/files/${file.file_id}/gcode-plates`);
            return (await plates.json()).filaments_by_plate;
          },
          { timeout: 30_000 },
        )
        .toMatchObject({
          1: [{ tool_index: 0, used_g: 60 }],
          2: [{ tool_index: 0, used_g: 60 }],
        });
      const shelf = await page.request.get(`${inventory}/spools`);
      const [{ selection_target }] = await shelf.json();
      expect(selection_target).toMatch(/^spoolman-target-/);
      const first = await page.request.post(queue, {
        data: {
          printer_id: printerId,
          file_id: file.file_id,
          strategy: "manual",
          plate_index: 1,
          spool_id: 1,
          spool_filament_id: 8,
          spool_selection_target: selection_target,
        },
      });
      expect(first.status(), await first.text()).toBe(201);
      const plateOne: PrintJobRead = await first.json();
      queued.push(plateOne.id);
      expect(plateOne.stock_held).toBeFalsy();

      await page.goto(`/models/${modelId}`);
      await collapseNavigationSidebar(page);
      await page.getByRole("tab", { name: /^Print/ }).click();
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const prepare = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await prepare.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await prepare.getByRole("radio", { name: /^Plate 02/ }).click();
      await prepare.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: new RegExp(`^${station}\\b`) }).click();
      await prepare.getByRole("button", { name: "Spool", exact: true }).click();
      await page.getByRole("option", { name: /^#1 · Brick/ }).click();
      await expect(prepare).toContainText(/20\s*g short/);
      await expect(prepare).toContainText("B04");
      await expectReadableDecision(prepare.getByText(/B04/));
      await expect(prepare).toContainText(station);
      const adding = page.waitForResponse(
        (response) => response.url().endsWith(queue) && response.request().method() === "POST",
      );
      await prepare.getByRole("button", { name: "Add to queue", exact: true }).click();
      const admission = await adding;
      expect(admission.status(), await admission.text()).toBe(201);
      const second: PrintJobRead = await admission.json();
      queued.push(second.id);
      expect(second).toMatchObject({ stock_held: true, plate_index: 2, state: "queued" });

      await page.goto("/printers?tab=queue");
      await collapseNavigationSidebar(page);
      const reviewStock = page.getByRole("button", { name: "Review stock", exact: true });
      const review = page.getByRole("dialog", { name: "Review stock", exact: true });
      await reviewStock.click();
      const shortage = review.getByRole("region", { name: "First stock shortage" });
      await expect(shortage).toContainText(station);
      await expect(shortage).toContainText(/plate 2/i);
      await expect(shortage).toContainText(/20\s*g short/);
      await expect(shortage).toContainText("B04");
      await expect(shortage).not.toContainText(/A02|A03/);
      for (const [label, grams] of [
        ["Observed", 100],
        ["Reserved", 60],
        ["Margin", 0],
        ["Free", 40],
      ] as const) {
        const reading = shortage.locator("dl > div").filter({ hasText: label });
        await expect(reading.getByRole("definition")).toHaveText(new RegExp(`^${grams}\\s*g$`));
        await expectReadableDecision(reading.getByRole("definition"));
      }
      const reviewHeight = await review.evaluate((dialog) => dialog.clientHeight);
      const openJob = review.getByRole("button", { name: `Review job #${second.id}`, exact: true });
      await shortage.getByRole("button", { name: `Review job #${second.id}` }).click();
      await review.getByRole("button", { name: "Reselect spools" }).click();
      await review.getByRole("button", { name: "Spool for the whole print" }).click();
      await page.getByRole("option", { name: /^#4 · Brick/ }).click();
      await expect(review).toHaveJSProperty("clientHeight", reviewHeight);
      const decision = `${inventory}/reservations/queue/${second.id}/decision`;
      const saved = page.waitForResponse((response) => response.url().endsWith(decision));
      const save = review.getByRole("button", { name: "Save replacement" });
      await expect(save).toBeInViewport({ ratio: 1 });
      await save.click();
      expect(await (await saved).json()).toMatchObject({ job_id: second.id, held: true });
      await page.reload();
      await collapseNavigationSidebar(page);
      const revised = await page.request.get(`${queue}/${second.id}/spools`);
      expect(await revised.json()).toMatchObject({
        selection_target,
        planned: [{ spool_id: 4, spool_filament_id: 8 }],
      });
      await reviewStock.click();
      await expect(review.getByText("First stock shortage")).toHaveCount(0);
      await openJob.click();
      await review.getByRole("button", { name: "Release hold" }).click();
      const confirm = page.getByRole("dialog", { name: "Release hold?", exact: true });
      const releasing = page.waitForResponse((response) => response.url().endsWith(decision));
      await confirm.getByRole("button", { name: "Release hold" }).click();
      expect(await (await releasing).json()).toMatchObject({ job_id: second.id, held: false });
      const savedQueue: PrintJobRead[] = await (await page.request.get(queue)).json();
      const ours = savedQueue.filter((row) => queued.includes(row.id));
      expect(ours).toHaveLength(2);
      for (const row of ours) {
        expect(row.state).toBe("queued");
        expect(row.stock_held).toBeFalsy();
        expect(row.dispatch_attempts).toBe(0);
      }
      expect(stock.writes).toEqual([]);
    } finally {
      try {
        for (const jobId of queued) await page.request.delete(`${queue}/${jobId}`);
        if (printerId) await page.request.delete(`/api/v1/printers/${printerId}`);
        if (modelId) await page.request.delete(`/api/v1/models/${modelId}`);
        const current = await page.request.get(inventory);
        const restored = await page.request.put(inventory, {
          headers: { "If-Match": current.headers().etag ?? "" },
          data: {
            enabled: original.enabled,
            base_url: original.base_url ?? "",
            write_enabled: original.write_enabled,
          },
        });
        expect(restored.ok(), await restored.text()).toBe(true);
      } finally {
        stock.server.close();
        stock.server.closeAllConnections();
      }
    }
  });
});
