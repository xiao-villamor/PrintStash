/**
 * Prepare print compares the filaments a G-code file needs with what the chosen
 * printer holds, through the real parser, material state and dialog. It has to
 * follow a spool loaded while the dialog is open, and must not start anything.
 */
import type { PrinterRead, PrintJobRead } from "@/types";
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "./util";

const emulator = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? "7530"}`;

test.describe("print filaments", () => {
  test("compares a file's filaments with the printer's slots", async ({ page }, testInfo) => {
    const suffix = Date.now();
    const modelName = `Two filament coupon ${suffix}`;
    const accepted = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `two-filaments-${suffix}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(
            `${gcodeFor(modelName)}\n; filament_type = PLA;PETG\n; filament_colour = #000000;#FFFFFF\n`,
          ),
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
    const printerName = `Two feed Klipper ${suffix}`;
    const registered = await page.request.post("/api/v1/printers", {
      data: { name: printerName, provider: "moonraker", moonraker_url: emulator },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const printer: PrinterRead = await registered.json();

    const load = async (slots: Array<{ material: string; color: string }>) => {
      const saved = await page.request.put(`/api/v1/printers/${printer.id}/material-state/manual`, {
        data: {
          slots: slots.map(({ material, color }, index) => ({
            slot_key: `manual${index}`,
            label: `Holder ${index + 1}`,
            state: "loaded",
            material_type: material,
            color_hex: color,
          })),
        },
      });
      expect(saved.ok(), await saved.text()).toBe(true);
    };

    try {
      await load([{ material: "PLA", color: "#000000" }]);
      await page.goto(`/models/${modelId}`);
      await collapseNavigationSidebar(page);
      await page.getByRole("tab", { name: /^Print/ }).click();
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await dialog.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: new RegExp(`^${printerName}\\b`) }).click();

      const needs = dialog
        .getByRole("region", { name: "Filaments in this file" })
        .getByRole("listitem");
      await expect(needs).toHaveText([/Black\s*PLA$/, /White\s*PETG\s*Not found$/]);
      await expect(
        dialog.getByRole("region", { name: "Recorded printer slots" }).getByRole("listitem"),
      ).toHaveText([/Holder 1\s*PLA/]);

      // ── The operator loads the missing spool with the dialog open ──
      await load([
        { material: "PLA", color: "#000000" },
        { material: "PETG", color: "#FFFFFF" },
      ]);
      await expect(needs.nth(1)).toHaveText(/White\s*PETG$/);
      await page.screenshot({ path: testInfo.outputPath("print-filaments.png") });

      const jobs: PrintJobRead[] = await (
        await page.request.get(`/api/v1/printers/${printer.id}/jobs`)
      ).json();
      expect(jobs.some((job) => job.file_id === fileId)).toBe(false);
    } finally {
      await page.request.delete(`/api/v1/printers/${printer.id}`);
      await page.request.delete(`/api/v1/models/${modelId}`);
    }
  });
});
