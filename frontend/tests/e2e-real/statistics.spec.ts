/*
 * Every Statistics tab shares the time range, held in the page URL. The real
 * desktop flow checks the selection across tabs and a reload without
 * depending on the vault's starting print history.
 */
import { test, expect } from "./helpers";
import { collapseNavigationSidebar, modelCard, openModelPage, uploadModel } from "./util";

test.describe("Statistics", () => {
  test("keeps the time range across tabs and a reload", async ({ page }) => {
    await page.goto("/statistics");
    await collapseNavigationSidebar(page);

    const picker = page.getByRole("button", { name: /^Time range:/ });
    const all = page.waitForResponse((response) =>
      response.url().includes("/models/stats/prints?period=all"),
    );
    await picker.click();
    await page
      .getByRole("dialog", { name: "Time range" })
      .getByRole("button", { name: "All history" })
      .click();
    expect((await all).ok()).toBe(true);
    await page.getByRole("tab", { name: "Rankings" }).click();
    await expect(picker).toHaveAccessibleName("Time range: All history");

    const month = page.waitForResponse(
      (response) =>
        response.url().includes("/models/stats/prints?from=") && response.url().includes("&to="),
    );
    await picker.click();
    await page
      .getByRole("dialog", { name: "Time range" })
      .getByRole("button", { name: "This month" })
      .click();
    expect((await month).ok()).toBe(true);
    await expect(page).toHaveURL(/range=thisMonth/);

    await page.getByRole("tab", { name: "Time series" }).click();
    await expect(picker).toHaveAccessibleName(/^Time range: This month, /);
    await page.reload();
    await expect(page.getByRole("button", { name: /^Time range: This month, / })).toBeVisible();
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
  test("corrects a failure category in the jobs behind a printer revision", async ({ page }) => {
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
      const href = await modelCard(page, name).getAttribute("href");
      expect(href).toMatch(/^\/models\/\d+/);
      modelPath = `/api/v1${href!.split("?")[0]}`;
      const model = await page.request.get(modelPath);
      expect(model.ok()).toBe(true);
      const { files } = await model.json();
      const file = files.find((item: { file_type: string }) => item.file_type === "gcode");
      expect(file).toBeDefined();
      const completed = await page.request.post(`${modelPath}/print-jobs`, {
        data: { file_id: file.id, printer_id: printerId, state: "completed" },
      });
      expect(completed.ok()).toBe(true);
      const failed = await page.request.post(`${modelPath}/print-jobs`, {
        data: {
          file_id: file.id,
          printer_id: printerId,
          state: "failed",
          failure_category: "adhesion",
        },
      });
      expect(failed.ok()).toBe(true);
      const { id: failedId } = await failed.json();

      await page.goto("/statistics");
      await collapseNavigationSidebar(page);
      await page.getByRole("tab", { name: "Printer history" }).click();
      await page.getByRole("button", { name: /^Time range:/ }).click();
      await page
        .getByRole("dialog", { name: "Time range" })
        .getByRole("button", { name: "Last 7 days" })
        .click();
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
      await expect(jobs.getByText("Failed", { exact: true })).toBeVisible();
      await jobs.getByRole("button", { name: "Edit failure category: Adhesion" }).click();
      const editor = page.getByRole("dialog", { name: "Edit failure category", exact: true });
      await expect(editor.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
      await editor.getByRole("button", { name: "Failure category", exact: true }).click();
      await page.getByRole("option", { name: "Nozzle clog", exact: true }).click();
      await editor.getByRole("button", { name: "Cancel", exact: true }).click();
      await jobs.getByRole("button", { name: "Edit failure category: Adhesion" }).click();
      await editor.getByRole("button", { name: "Failure category", exact: true }).click();
      await page.getByRole("option", { name: "Nozzle clog", exact: true }).click();
      const correction = page.waitForResponse(
        (response) =>
          response.request().method() === "PATCH" &&
          response.url().endsWith(`/print-jobs/${failedId}/failure-category`),
      );
      await editor.getByRole("button", { name: "Save", exact: true }).click();
      expect((await correction).ok()).toBe(true);
      await expect(
        jobs.getByRole("button", { name: "Edit failure category: Nozzle clog" }),
      ).toBeVisible();
      const history = await page.request.get(`${modelPath}/print-jobs`);
      expect(history.ok()).toBe(true);
      expect(await history.json()).toEqual(
        expect.arrayContaining([
          expect.objectContaining({ id: failedId, failure_category: "clog" }),
        ]),
      );
    } finally {
      if (modelPath) expect((await page.request.delete(modelPath)).ok()).toBe(true);
      expect((await page.request.delete(`/api/v1/printers/${printerId}`)).ok()).toBe(true);
    }
  });
});
