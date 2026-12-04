/*
 * Overview and Rankings share the reporting period. The real desktop flow
 * checks the persisted selection across tabs without depending on the vault's
 * starting print history.
 */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, openModelPage, uploadModel } from "./util";

test.describe("Statistics", () => {
  test("keeps the reporting period when switching to Rankings", async ({ page }) => {
    await page.goto("/statistics");
    await collapseNavigationSidebar(page);

    const period = page.getByRole("combobox", { name: "Period" });
    const result = page.waitForResponse((response) =>
      response.url().includes("/models/stats/prints?period=all"),
    );
    await period.selectOption("all");
    expect((await result).ok()).toBe(true);

    await page.getByRole("tab", { name: "Rankings" }).click();
    await expect(period).toHaveValue("all");
  });

  test("persists the failures panel for a manually recorded print", async ({ page }) => {
    const name = `statistics-failure-${Date.now()}`;
    const printer = "Statistics workshop printer";
    await uploadModel(page, name);
    await openModelPage(page, name);
    const modelPath = `/api/v1${new URL(page.url()).pathname}`;

    try {
      const response = await page.request.get(modelPath);
      expect(response.ok()).toBe(true);
      const { files } = await response.json();
      const job = await page.request.post(`${modelPath}/print-jobs`, {
        data: { file_id: files[0].id, printer_name: printer, state: "failed" },
      });
      expect(job.ok()).toBe(true);

      await page.goto("/statistics");
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: "Customize" }).click();
      await page.getByRole("checkbox", { name: "Failures by printer" }).check();
      await page.keyboard.press("Escape");
      await expect(page.getByText(printer)).toBeVisible();

      await page.reload();
      await expect(page.getByText(printer)).toBeVisible();
    } finally {
      expect((await page.request.delete(modelPath)).ok()).toBe(true);
    }
  });
  test("opens the jobs behind a printer revision", async ({ page }) => {
    const name = `Statistics bracket ${Date.now()}`;
    const printerName = `Statistics bench ${Date.now()}`;
    const created = await page.request.post("/api/v1/printers", {
      data: {
        name: printerName,
        provider: "moonraker",
        moonraker_url: `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`,
      },
    });
    expect(created.ok()).toBe(true);
    const { id: printerId } = await created.json();
    let modelPath: string | undefined;
    try {
      await uploadModel(page, name, { gcode: true });
      await openModelPage(page, name);
      modelPath = `/api/v1${new URL(page.url()).pathname}`;
      const model = await page.request.get(modelPath);
      expect(model.ok()).toBe(true);
      const { files } = await model.json();
      const file = files.find((item: { file_type: string }) => item.file_type === "gcode");
      expect(file).toBeDefined();
      for (const state of ["completed", "failed"]) {
        const job = await page.request.post(`${modelPath}/print-jobs`, {
          data: { file_id: file.id, printer_id: printerId, state },
        });
        expect(job.ok()).toBe(true);
      }

      await page.goto("/statistics");
      await collapseNavigationSidebar(page);
      await page.getByRole("tab", { name: "Printer history" }).click();
      await page.getByRole("combobox", { name: "Period" }).selectOption("7d");
      await page.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: printerName }).click();
      const row = page
        .getByRole("table", { name: "G-code revisions" })
        .getByRole("row")
        .filter({ hasText: name });
      await expect(row).toContainText("50% (1 of 2)");
      await row.getByRole("button", { name: "View jobs" }).click();
      await page.getByRole("combobox", { name: "Status" }).selectOption("failed");
      const jobs = page.getByRole("table", { name: "Print jobs" });
      await expect(jobs.getByRole("row")).toHaveCount(2);
      await expect(jobs.getByRole("cell", { name: "Failed", exact: true })).toBeVisible();
    } finally {
      if (modelPath) expect((await page.request.delete(modelPath)).ok()).toBe(true);
      expect((await page.request.delete(`/api/v1/printers/${printerId}`)).ok()).toBe(true);
    }
  });
});
