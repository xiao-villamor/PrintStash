/**
 * "What can I print now?" from a sliced upload to the print composer, against a
 * real printer emulator: the Model is listed for the filament that is loaded,
 * leaves the list when that filament changes, and prints where the list said.
 */
import type { PrinterRead } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

test.describe("ready to print", () => {
  test("prints a Model found for the loaded filament", async ({ page }, testInfo) => {
    const suffix = Date.now();
    const model = `Ready clip ${suffix}`;
    const machine = `Workhorse ${suffix}`;
    const accepted = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `ready-${suffix}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(
            `${gcodeFor(model)}\n; filament_type = PLA\n; printer_model = ${machine}\n; nozzle_diameter = 0.4\n`,
          ),
        },
        model_name: model,
      },
    });
    expect(accepted.status(), await accepted.text()).toBe(202);
    const { job_id: ingestId } = await accepted.json();
    await completedJob(page, accepted);
    const { model_id: modelId } = await (await page.request.get(`/api/v1/jobs/${ingestId}`)).json();
    const registered = await page.request.post("/api/v1/printers", {
      data: {
        name: `Bench ${suffix}`,
        provider: "moonraker",
        moonraker_url: emulator,
        model_name: machine,
      },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const printer: PrinterRead = await registered.json();
    const load = async (material: string) => {
      const saved = await page.request.put(`/api/v1/printers/${printer.id}/material-state/manual`, {
        data: {
          tools: [{ tool_key: "tool0", label: "Hotend", nozzle_diameter_mm: 0.4 }],
          slots: [
            { slot_key: "manual0", label: "Spool", state: "loaded", material_type: material },
          ],
        },
      });
      expect(saved.ok(), await saved.text()).toBe(true);
    };

    try {
      await load("PETG");
      await page.goto("/?type=all&sort=date-desc");
      await page.getByRole("button", { name: "Ready to print", exact: true }).click();
      await page.getByRole("combobox", { name: "Printer" }).selectOption(printer.name);
      await page.getByRole("combobox", { name: "Done within" }).selectOption("1 h");
      await expect(page).toHaveURL(new RegExp(`ready=${printer.id}&.*ready_within=3600`));
      await expect(page.getByText("No loaded filament matches")).toBeVisible();

      await load("PLA");
      await page.reload();
      await collapseNavigationSidebar(page);
      const ready = page.getByRole("region", { name: "Ready to print" });
      await expect(ready.getByText(model)).toBeVisible();
      await expect(
        ready.getByTitle(new RegExp(`^${printer.name} · 30m 12s · 6\\.8`)),
      ).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("ready.png") });

      await ready.getByRole("button", { name: `Print ${model} on ${printer.name}` }).click();
      const composer = page.getByRole("dialog", { name: "Send Rev 1 to printer" });
      await expect(composer.getByRole("button", { name: "Destination" })).toContainText(
        printer.name,
      );
      await page.screenshot({ path: testInfo.outputPath("composer.png") });
      const sent = page.waitForResponse(
        (response) =>
          response.request().method() === "POST" &&
          response.url().includes(`/api/v1/printers/${printer.id}/`),
      );
      await composer.getByRole("button", { name: "Send to printer" }).click();
      expect((await sent).ok()).toBe(true);
    } finally {
      await page.request.delete(`/api/v1/printers/${printer.id}`);
      await page.request.delete(`/api/v1/models/${modelId}`);
    }
  });
});
