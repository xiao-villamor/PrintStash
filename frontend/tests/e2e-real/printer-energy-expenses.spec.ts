/** Administrative electricity settings and expenses persist through the real application. */
import { expect, test } from "./helpers";
import { collapseNavigationSidebar, gcodeFor } from "./util";

test.describe("Production expenses", () => {
  test("persists a packaging template scoped only to shipments", async ({ page }) => {
    const label = `Shipping box ${Date.now()}`;
    await page.goto("/statistics?tab=costs&view=expenses");
    await collapseNavigationSidebar(page);
    const manage = page.getByRole("button", { name: "Manage templates" });
    await manage.click();
    await page.getByRole("button", { name: "New template" }).click();
    const dialog = page.getByRole("dialog", { name: "New template" });
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByLabel("Expense label").fill(label);
    await dialog.getByRole("combobox", { name: "Category" }).selectOption("packaging");
    await dialog.getByLabel("Amount", { exact: true }).fill("1,15");
    await dialog.getByRole("checkbox", { name: "Per period" }).uncheck();
    await dialog.getByRole("checkbox", { name: "Per shipment" }).check();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    const actions = page.getByRole("button", { name: label });
    await expect(actions).toBeVisible();
    await page.reload();
    await manage.click();
    await actions.click();
    await page.getByRole("menuitem", { name: "Revise template" }).click();
    const revision = page.getByRole("dialog", { name: "Revise template" });
    await expect(revision.getByRole("combobox", { name: "Category" })).toHaveValue("packaging");
    await expect(revision.getByRole("checkbox", { name: "Per shipment" })).toBeChecked();
    await expect(revision.getByRole("checkbox", { checked: true })).toHaveCount(1);
    await expect(revision.getByLabel("Amount", { exact: true })).toHaveValue(/^1[.,]150*$/);
    await page.keyboard.press("Escape");
    await actions.click();
    await page.getByRole("menuitem", { name: "Archive template" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Archive template" }).click();
    await expect(actions).toHaveCount(0);
  });

  test("shows Home Assistant connection setup without contacting a meter", async ({ page }) => {
    await page.goto("/settings?section=energy");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Add connection" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Token", { exact: true })).toHaveAttribute("type", "password");
    await dialog.getByRole("checkbox", { name: "Allow unencrypted HTTP" }).click();
    await expect(dialog.getByText(/HTTP can expose credentials/)).toBeVisible();
  });

  test("downloads a report reconciled to the recorded period expense", async ({ page }) => {
    const reference = `Workshop rent ${Date.now()}`;
    // The real backend keeps earlier runs and retries. A past month of its own
    // (1980-2019) keeps the period total equal to this run's single expense;
    // a report counts nothing after its as-of time.
    const slot = Date.now() % 480;
    const month = `${1980 + Math.floor(slot / 12)}-${String((slot % 12) + 1).padStart(2, "0")}`;
    const next = new Date(`${month}-01T00:00:00Z`);
    next.setUTCMonth(next.getUTCMonth() + 1);
    const nextMonth = next.toISOString().slice(0, 7);
    const lastDay = new Date(next.getTime() - 86_400_000).toISOString().slice(0, 10);
    await page.goto("/statistics?tab=costs&view=expenses");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Record period expense" }).click();
    const dialog = page.getByRole("dialog", { name: "Record period expense" });
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByLabel("Period reference").fill(reference);
    await dialog.getByLabel("Period start (local time)").fill(`${month}-01T00:00`);
    await dialog.getByLabel("Period end (exclusive, local time)").fill(`${nextMonth}-01T00:00`);
    await dialog.getByLabel("Expense date (local time)").fill(`${month}-06T09:00`);
    await dialog.getByRole("button", { name: "Add expense" }).click();
    await dialog.getByLabel("Label", { exact: true }).fill("Rental");
    await dialog.getByLabel("Amount", { exact: true }).fill("14.65");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByRole("dialog", { name: reference })).toBeVisible();
    await page.goto(
      `/statistics?tab=costs&view=reports&reportFrom=${month}-01&through=${lastDay}&currency=EUR`,
    );
    await page.getByRole("button", { name: "Records", exact: true }).click();
    const ledger = page.getByRole("region", { name: "Reconcile costs" }).getByRole("row");
    await expect(ledger).toHaveCount(2);
    await expect(ledger.nth(1)).toHaveAccessibleName(/^Period 1 14\.65 EUR/);
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download CSV ZIP" }).click();
    expect((await download).suggestedFilename()).toBe("cost-report.zip");
  });
});

test.describe("Attempt reconciliation", () => {
  test.use({ timezoneId: "America/Los_Angeles" });

  test("keeps the material review visible in the report after saving a partial receipt", async ({
    page,
  }) => {
    const name = `Material review ${Date.now()}`;
    const upload = await page.request.post("/api/v1/ingest/orca", {
      multipart: {
        file: {
          name: `${name}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(name)),
        },
        model_name: name,
      },
    });
    expect(upload.status()).toBe(202);
    const path = `/api/v1/jobs/${(await upload.json()).job_id}`;
    await expect
      .poll(async () => (await (await page.request.get(path)).json()).state)
      .toBe("completed");
    const { model_id: model, file_id: file } = await (await page.request.get(path)).json();
    await expect
      .poll(async () => {
        const response = await page.request.get(`/api/v1/files/${file}/derivatives`);
        return (await response.json()).find((item: { kind: string }) => item.kind === "metadata")
          ?.state;
      })
      .toBe("ready");
    const job = await page.request.post(`/api/v1/models/${model}/print-jobs`, {
      data: {
        file_id: file,
        printer_name: name,
        started_at: "2025-03-07T10:00:00Z",
        finished_at: "2025-03-07T10:30:00Z",
      },
    });
    expect(job.ok(), await job.text()).toBe(true);
    const { id } = await job.json();
    await page.goto(`/models/${model}?tab=history`);
    await collapseNavigationSidebar(page);
    await page
      .getByRole("list", { name: "Print history" })
      .getByRole("button", { name: new RegExp(` on ${name}`) })
      .click();
    await page.getByRole("button", { name: "Attempt history" }).click();
    const dialog = page.getByRole("dialog", { name: "Attempt history" });
    await dialog.getByRole("button", { name: /^Attempt 1 ·/ }).click();
    await expect(dialog.locator("dt", { hasText: /^Started$/ }).locator("+ dd")).toContainText(
      "2025",
    );
    const warning = /Review the quantity, rate, and currency/;
    await expect(dialog.getByText(warning)).toBeVisible();
    await dialog.getByRole("button", { name: "Reconcile attempt" }).click();
    await dialog.getByLabel("Currency", { exact: true }).fill("EUR");
    await dialog.getByLabel("Reason (required)", { exact: true }).fill("Historical run in EUR");
    await dialog.getByRole("button", { name: "Save reconciliation" }).click();
    await expect(dialog.getByText("Saved receipt revision 1.")).toBeVisible();
    await page.goto(
      "/statistics?tab=costs&view=reports&reportFrom=2025-04-01&through=2025-04-30&currency=USD",
    );
    await page.getByRole("button", { name: /–.*USD/ }).click();
    const picker = page.getByRole("dialog", { name: "Report period" });
    await picker.getByRole("button", { name: "Saturday, March 1, 2025" }).click();
    await picker.getByRole("button", { name: "Monday, March 31, 2025" }).click();
    await picker.getByLabel("Currency").fill("EUR");
    await picker.getByRole("button", { name: "Apply" }).click();
    await page.getByRole("button", { name: "Records", exact: true }).click();
    await page.getByRole("button", { name: new RegExp(`^Attempt #.+ · Job #${id}\\b`) }).click();
    await expect(page.getByText(warning)).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Back to report" }).click();
    await page.getByRole("button", { name: "Trends", exact: true }).click();
    await expect(page.getByRole("rowheader", { name: "Mar 7", exact: true })).toBeVisible();
  });
});
