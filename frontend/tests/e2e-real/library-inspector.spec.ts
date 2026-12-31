/** Inline revision outcomes persist through the real manual-print owner and a fresh Library read. */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, gcodeFor, modelCard, uploadModel } from "./util";
import type { ModelPrintJobRead, ModelRead } from "../../src/types";

test.describe("Library inline inspector", () => {
  test("keeps toolpath controls on the full Model page", async ({ page }) => {
    const name = `e2e-inspector-toolpath-${Date.now()}`;
    await uploadModel(page, name, {
      gcode: true,
      gcodeFile: {
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(
          `${gcodeFor(name)}\n;TYPE:Outer wall\nG1 X10 Y10 E1\nG1 Z0.4\n;TYPE:Sparse infill\nG1 X20 Y10 E2`,
        ),
      },
    });
    await collapseNavigationSidebar(page);
    const card = modelCard(page, name);
    const href = await card.getAttribute("href");
    const match = href?.match(/^\/models\/(\d+)/);
    if (!match) throw new Error("Uploaded Model card has no model route");
    const modelId = Number(match[1]);
    try {
      await card.click();
      const drawer = page.locator("#model-drawer");
      await expect(drawer.getByRole("region", { name: "Preview", exact: true })).toBeVisible();
      await expect(drawer.getByRole("tablist")).toHaveCount(0);
      await expect(drawer.getByRole("complementary", { name: "Toolpath controls" })).toHaveCount(0);
      await drawer.getByRole("link", { name: "Open page" }).click();
      const preview = page.getByRole("region", { name: "Preview", exact: true });
      await preview.getByRole("button", { name: "G-code", exact: true }).click();
      const panel = preview.getByRole("complementary", { name: "Toolpath controls" });
      await expect(panel.getByRole("slider")).toBeVisible();
      await panel.getByRole("button", { name: "Previous layer" }).click();
      await expect(panel.getByRole("spinbutton", { name: "Layer number" })).toHaveValue("1");
      const outerWall = panel.getByRole("button", { name: "Outer wall" });
      await outerWall.click();
      await expect(outerWall).toHaveAttribute("aria-pressed", "false");
      await panel.getByRole("button", { name: "Show all" }).click();
      await expect(outerWall).toHaveAttribute("aria-pressed", "true");
      await page.screenshot({ path: test.info().outputPath("toolpath-layers.png") });
      await panel.getByRole("tab", { name: "View", exact: true }).click();
      await preview.getByRole("button", { name: "Top", exact: true }).click();
      await expect(preview.getByRole("button", { name: "Top", exact: true })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await panel.getByRole("button", { name: "Travel", exact: true }).click();
      await expect(panel.getByRole("button", { name: "Travel", exact: true })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await preview.getByRole("button", { name: "Fit to view" }).click();
      await expect(preview.getByRole("button", { name: "Top", exact: true })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      const fromAbove = await preview.locator("canvas").screenshot();
      await preview.getByRole("button", { name: "Isometric" }).click();
      await expect(preview.getByRole("button", { name: "Isometric" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await expect
        .poll(async () => (await preview.locator("canvas").screenshot()).equals(fromAbove))
        .toBe(false);
      await expect(preview.locator("canvas")).toBeVisible();
      await page.screenshot({ path: test.info().outputPath("toolpath-view.png") });
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
      expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBe(true);
    }
  });

  test("persists a failed revision outcome after opening the inspected Model", async ({ page }) => {
    const stamp = Date.now();
    const name = `e2e-inspector-${stamp}`;
    const printerName = `Inspector rig ${stamp}`;
    const note = `Corner lifted ${stamp}`;
    const created = await page.request.post("/api/v1/printers", {
      data: {
        name: printerName,
        provider: "moonraker",
        moonraker_url: `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`,
      },
    });
    expect(created.ok()).toBe(true);
    const printer: { id: number } = await created.json();
    let modelId: number | null = null;
    try {
      await uploadModel(page, name, { gcode: true });
      const card = modelCard(page, name);
      const href = await card.getAttribute("href");
      const match = href?.match(/^\/models\/(\d+)/);
      if (!match) throw new Error("Uploaded Model card has no model route");
      modelId = Number(match[1]);
      const detail = await page.request.get(`/api/v1/models/${modelId}`);
      expect(detail.ok()).toBe(true);
      const model: ModelRead = await detail.json();
      const file = model.files.find((item) => item.file_type === "gcode");
      if (!file) throw new Error("Uploaded Model has no G-code revision");

      await card.click();
      const drawer = page.locator("#model-drawer");
      await expect(drawer).toBeVisible();
      expect(new URL(page.url()).pathname).toBe("/");
      await drawer
        .getByRole("combobox", { name: "Printer for printing and logging" })
        .selectOption(String(printer.id));
      await expect(
        drawer.getByRole("button", { name: "Send to printer", exact: true }),
      ).toBeEnabled();
      await expect(drawer.getByRole("button", { name: "Failed", exact: true })).toHaveCount(0);
      await drawer.getByRole("link", { name: "Open page", exact: true }).click();
      await page.getByRole("tab", { name: /^Print\b/ }).click();
      await page
        .getByRole("list", { name: "Revisions", exact: true })
        .getByRole("button", { name: /^Rev 1\b/ })
        .press("2");
      const result = page.getByRole("dialog", { name: "Record result", exact: true });
      const failureNote = result.getByRole("textbox", { name: /What went wrong/ });
      await expect(failureNote).toBeFocused();
      await result.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: printerName, exact: true }).click();
      await failureNote.fill(note);
      const accepted = page.waitForResponse(
        (response) =>
          response.request().method() === "POST" &&
          new URL(response.url()).pathname === `/api/v1/models/${modelId}/print-jobs`,
      );
      await failureNote.press("Control+Enter");
      const response = await accepted;
      expect(response.ok()).toBe(true);
      const receipt: ModelPrintJobRead = await response.json();
      expect(receipt).toMatchObject({
        file_id: file.id,
        printer_id: printer.id,
        printer_name: printerName,
        state: "failed",
        source: "manual",
        error: note,
      });
      expect(receipt.id).toBeGreaterThan(0);
      const historyResponse = await page.request.get(`/api/v1/models/${modelId}/print-jobs`);
      expect(historyResponse.ok()).toBe(true);
      const persisted: ModelPrintJobRead[] = await historyResponse.json();
      expect(persisted).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            id: receipt.id,
            file_id: file.id,
            printer_id: printer.id,
            state: "failed",
            error: note,
          }),
        ]),
      );

      await page.reload();
      await page.getByRole("tab", { name: /^Activity\b/ }).click();
      const recorded = page.getByRole("tabpanel", { name: /^Activity\b/ });
      await expect(recorded.getByText(note, { exact: true })).toBeVisible();
      await expect(recorded.getByText(new RegExp(printerName))).toBeVisible();
    } finally {
      if (modelId !== null) {
        expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBe(true);
        expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).ok()).toBe(true);
      }
      expect((await page.request.delete(`/api/v1/printers/${printer.id}`)).ok()).toBe(true);
    }
  });
});
