/**
 * What people read about money, prints and space stays true to its scope: which
 * file and which run a budget prices, when an expense counts, which prints a
 * total leaves out, and what the library figures cover.
 */
import type { APIRequestContext } from "@playwright/test";
import { expect, test, type Page } from "./helpers";
import { collapseNavigationSidebar, gcodeFor, ingestModelFixture, stlFor } from "./util";

const HOUR = 3_600_000;
const iso = (time: number) => new Date(time).toISOString();

const UNREACHABLE = "http://127.0.0.1:9";
const moonraker = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;

async function printed(request: APIRequestContext, printer: number, file: number): Promise<number> {
  const started = await request.post(`/api/v1/printers/${printer}/send`, {
    data: { file_id: file, start_print: true },
  });
  expect(started.ok(), await started.text()).toBe(true);
  const { id } = await started.json();
  const jobs = `/api/v1/printers/${printer}/jobs?job_id=${id}`;
  await expect
    .poll(async () => (await (await request.get(jobs)).json())[0].state, { timeout: 45_000 })
    .toBe("completed");
  return id;
}

async function aModel(page: Page, name: string, artifact: "gcode" | "stl" = "gcode") {
  const accepted = await ingestModelFixture(page, name, artifact);
  const job = await page.request.get(`/api/v1/jobs/${accepted.job_id}`);
  const { model_id: model, file_id: file }: { model_id: number; file_id: number } =
    await job.json();
  return { model, file };
}

type RequestBody = NonNullable<Parameters<APIRequestContext["post"]>[1]>["data"];

async function create(request: APIRequestContext, path: string, data: RequestBody) {
  const response = await request.post(path, {
    data,
    headers: { "Idempotency-Key": crypto.randomUUID() },
  });
  expect(response.status(), await response.text()).toBe(201);
  return response.json();
}

async function emulatedPrinter(request: APIRequestContext, name: string): Promise<number> {
  const added = await request.post("/api/v1/printers", {
    data: { name, moonraker_url: moonraker, provider: "moonraker" },
  });
  expect(added.ok(), await added.text()).toBe(true);
  return (await added.json()).id;
}

async function recordReceipt(request: APIRequestContext, job: number) {
  const attempts = await request.get(`/api/v1/print-jobs/${job}/attempts`);
  const { items }: { items: { id: number }[] } = await attempts.json();
  const address = `/api/v1/production-attempts/${items[0].id}`;
  const manual = { currency: "USD", material: "0.42" };
  const close = async () => {
    const proposal = await request.get(`${address}/cost`);
    const { version, preview_hash } = await proposal.json();
    return request.post(`${address}/reconcile`, {
      headers: { "Idempotency-Key": crypto.randomUUID() },
      data: { manual, reason: "Weighed", version, preview_hash },
    });
  };
  let closed = await close();
  await expect
    .poll(async () => {
      const changed = (await closed.text()).includes("attempt_cost_changed");
      if (changed) closed = await close();
      return changed;
    })
    .toBe(false);
  expect(closed.ok(), await closed.text()).toBe(true);
}

async function openPeriodExpense(page: Page) {
  await page.goto("/statistics?tab=costs&view=expenses");
  await collapseNavigationSidebar(page);
  await page.getByRole("button", { name: "Record period expense" }).click();
  return page.getByRole("dialog", { name: "Record period expense" });
}

test.describe("Budget of a file", () => {
  test("follows a revision link with the budget of its own run", async ({ page }, info) => {
    const name = `Budget clip ${Date.now()}`;
    const { model, file } = await aModel(page, name);
    const costing = `/api/v1/files/${file}/production-cost`;
    const base = await (await page.request.get(costing)).json();
    const saved = await page.request.put(costing, {
      headers: {
        "If-Match": `"model-${model}-e${base.edit_epoch}-v${base.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      data: {
        estimate: {
          pieces: 1,
          print_minutes: 30,
          materials: [{ name: "PLA", grams: 50, cost_per_kg: 20, spool_id: null }],
          printer: null,
          pricing: { margin_percent: 0, tax_percent: 0 },
        },
      },
    });
    expect(saved.ok(), await saved.text()).toBe(true);
    const added = await page.request.post(`/api/v1/models/${model}/gcode-revisions`, {
      multipart: {
        file: {
          name: `${name}-b.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(`${name} b`)),
        },
      },
    });
    expect(added.ok(), await added.text()).toBe(true);
    const { files }: { files: { id: number; original_filename: string }[] } = await added.json();
    const second = files.find((item) => item.id !== file)!;

    await page.goto(`/models/${model}?tab=costing&revision=${second.id}`);
    await collapseNavigationSidebar(page);
    const chosen = page.getByLabel("File", { exact: true });
    await expect(chosen).toHaveValue(String(second.id));
    const others = page.getByRole("group", { name: "Other saved estimates" });
    await expect(others.getByRole("button", { name: `Rev 1 · ${name}.gcode` })).toBeVisible();

    const form = page.getByRole("form", { name: "Production estimate" });
    await form.getByRole("button", { name: "Edit inputs" }).click();
    await form.getByLabel("Material name").fill("PLA");
    await form.getByLabel("Filament per print").fill("100");
    await form.getByLabel(/Cost per kg/).fill("20");
    await form.getByLabel("Pieces per print").fill("3");
    await expect(form.getByLabel("Cost per print").getByText("$2.00")).toHaveCount(2);
    await expect(form.getByLabel("Cost per piece").getByText("$0.67").first()).toBeVisible();
    await page.screenshot({ path: info.outputPath("budget-of-run.png") });

    await form.getByRole("button", { name: "Expanded budget" }).click();
    await form.getByRole("button", { name: "Preview budget" }).click();
    const preview = form.getByRole("group", { name: "Production cost preview" });
    await expect(preview).toBeFocused();
    await expect(preview.getByRole("heading", { name: /preview/ })).toBeInViewport();
    await page.screenshot({ path: info.outputPath("budget-preview.png") });

    await others.getByRole("button").click();
    await expect(chosen).toHaveValue(String(file));
    await expect(form.getByLabel("Cost per piece").getByText("$1.00").first()).toBeVisible();
    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
  });
});

test.describe("Budget of another design version", () => {
  test("leads from a new version to the estimate of the first", async ({ page }, info) => {
    const name = `Versioned clip ${Date.now()}`;
    const { model, file } = await aModel(page, name, "stl");
    const costing = `/api/v1/files/${file}/production-cost`;
    const base = await (await page.request.get(costing)).json();
    const saved = await page.request.put(costing, {
      headers: {
        "If-Match": `"model-${model}-e${base.edit_epoch}-v${base.edit_version}"`,
        "X-PrintStash-Edit-Contract": "conditional-v1",
      },
      data: {
        estimate: {
          pieces: 1,
          print_minutes: 30,
          materials: [{ name: "PLA", grams: 50, cost_per_kg: 20, spool_id: null }],
          printer: null,
          pricing: { margin_percent: 0, tax_percent: 0 },
        },
      },
    });
    expect(saved.ok(), await saved.text()).toBe(true);

    await page.goto(`/models/${model}?tab=files`);
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "New version", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "New design version" });
    await dialog
      .locator('input[type="file"]')
      .first()
      .setInputFiles({
        name: `${name} b.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(stlFor(`${name} b`)),
      });
    await dialog.getByRole("button", { name: "Create version" }).click();
    await expect(dialog).toHaveCount(0, { timeout: 60_000 });

    await page.goto(`/models/${model}?tab=costing&version=2`);
    const others = page.getByRole("group", { name: "Other saved estimates" });
    await expect(others).toContainText("Other files of this Model do.");
    await page.screenshot({ path: info.outputPath("version-other-estimate.png") });
    await others.getByRole("button", { name: `v1 · STL · ${name}.stl` }).click();
    await expect(page).toHaveURL(new RegExp(`version=1`));
    const perPiece = page.getByLabel("Cost per piece").getByText("$1.00").first();
    await expect(perPiece).toBeVisible();
    await page.reload();
    await expect(perPiece).toBeVisible();
    await page.goBack();
    await expect(others).toBeVisible();
    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
  });
});

test.describe("Prints that lack a datum", () => {
  test("counts a print that no Model owns", async ({ page }, info) => {
    const name = `Outside ${Date.now()}`;
    const printer = await emulatedPrinter(page.request, name);
    const jobs = `/api/v1/printers/${printer}/jobs`;
    await expect
      .poll(
        async () => (await (await page.request.get(`/api/v1/printers/${printer}`)).json()).status,
      )
      .toBe("ready");
    const started = await page.request.post(`${moonraker}/server/files/upload`, {
      multipart: {
        print: "true",
        file: {
          name: `${name}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(name)),
        },
      },
    });
    expect(started.ok()).toBe(true);
    await expect
      .poll(async () => (await (await page.request.get(jobs)).json())[0]?.state, {
        timeout: 45_000,
      })
      .toBe("completed");

    await page.goto("/statistics?tab=rankings&range=7d");
    await collapseNavigationSidebar(page);
    await expect(
      page
        .getByText(/^Completed prints without a Model in the library: [1-9]/)
        .filter({ visible: true }),
    ).toBeVisible();
    await page.screenshot({ path: info.outputPath("without-model.png") });
    await page.goto("/home");
    await expect(
      page
        .getByText(/^Completed prints without a Model in the library: [1-9]/)
        .filter({ visible: true }),
    ).toBeVisible();
    await page.screenshot({ path: info.outputPath("home-without-model.png") });
    expect((await page.request.delete(`/api/v1/printers/${printer}`)).ok()).toBe(true);
  });

  test("tells a short print time from a missing one", async ({ page }, info) => {
    const stamp = Date.now();
    const { model, file } = await aModel(page, `Timed ${stamp}`, "stl");
    const added = await page.request.post(`/api/v1/models/${model}/gcode-revisions`, {
      multipart: {
        file: {
          name: `Short ${stamp}.gcode`,
          mimeType: "text/plain",
          buffer: Buffer.from(gcodeFor(`Short ${stamp}`).replace("30m 12s", "40s")),
        },
      },
    });
    expect(added.ok(), await added.text()).toBe(true);
    const { files }: { files: { id: number }[] } = await added.json();
    const short = files.find((item) => item.id !== file)!;
    await expect
      .poll(async () => {
        const read = await (await page.request.get(`/api/v1/models/${model}`)).json();
        return read.files.find((item: { id: number }) => item.id === short.id)?.metadata
          ?.estimated_time_s;
      })
      .toBe(40);
    const printers: number[] = [];
    for (const [name, printedFile] of [
      [`Untimed ${stamp}`, file],
      [`Short ${stamp}`, short.id],
    ] as const) {
      const added = await page.request.post("/api/v1/printers", {
        data: { name, provider: "moonraker", moonraker_url: UNREACHABLE },
      });
      expect(added.ok(), await added.text()).toBe(true);
      const { id: printer }: { id: number } = await added.json();
      printers.push(printer);
      const job = await page.request.post(`/api/v1/models/${model}/print-jobs`, {
        data: {
          printer_id: printer,
          file_id: printedFile,
          state: "completed",
          finished_at: iso(stamp - HOUR),
        },
      });
      expect(job.ok(), await job.text()).toBe(true);
    }
    await page.goto("/statistics?tab=rankings&range=7d");
    await collapseNavigationSidebar(page);
    const workload = page.getByRole("region", { name: "Printer workload" });
    await expect(workload.getByRole("row", { name: `Short ${stamp}` })).toContainText("40s");
    await page.screenshot({ path: info.outputPath("short-time.png") });
    await expect(workload.getByRole("row", { name: `Untimed ${stamp}` })).toHaveCount(0);
    for (const printer of printers) {
      expect((await page.request.delete(`/api/v1/printers/${printer}`)).ok()).toBe(true);
    }
    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
  });

  test("totals the filament cost its receipts recorded", async ({ page }, info) => {
    const name = `Priced ${Date.now()}`;
    const { model, file } = await aModel(page, name);
    const printer = await emulatedPrinter(page.request, name);
    await printed(page.request, printer, file);
    await recordReceipt(page.request, await printed(page.request, printer, file));

    const read = page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/v1/cost-reports",
    );
    await page.goto("/statistics?tab=costs&view=reports&report=prints&range=7d&currency=USD");
    await collapseNavigationSidebar(page);
    const { completed } = (await (await read).json()).totals.by_outcome;
    const coverage = `${completed.material_coverage.n} of ${completed.material_coverage.eligible}`;
    expect(completed.material_coverage.n).toBeGreaterThan(0);
    expect(completed.material_coverage.n).toBeLessThan(completed.material_coverage.eligible);
    const amount = `$${Number(completed.material_cost).toFixed(2)}`;
    await expect(page.getByText(amount, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(`${coverage} completed with a filament cost`)).toBeVisible();
    await page.screenshot({ path: info.outputPath("filament-cost.png") });
    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
    expect((await page.request.delete(`/api/v1/printers/${printer}`)).ok()).toBe(true);
  });
});

test.describe("Expenses and their dates", () => {
  test("names when a scheduled template starts", async ({ page }, info) => {
    const label = `Evening rate ${Date.now()}`;
    const item = await create(page.request, "/api/v1/expense-items", {
      currency: "EUR",
      scopes: ["period"],
      effective_from: iso(Date.now() + 26 * HOUR),
      line: { kind: "fixed", category: "overhead", label, amount: "14" },
    });

    const dialog = await openPeriodExpense(page);
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByRole("button", { name: "Choose an expense template" }).click();
    await dialog.getByLabel("Find a template").fill(label);

    await expect(dialog.getByText(new RegExp(`^${label} starts applying on `))).toBeVisible();
    await page.screenshot({ path: info.outputPath("template-upcoming.png") });
    const { version } = item;
    const archived = await page.request.patch(`/api/v1/expense-items/${item.id}`, {
      headers: { "Idempotency-Key": crypto.randomUUID() },
      data: { action: "archive", version },
    });
    expect(archived.ok(), await archived.text()).toBe(true);
  });

  test("tells a negative expense from a missing one", async ({ page }, info) => {
    const dialog = await openPeriodExpense(page);
    await dialog.getByLabel("Currency").fill("EUR");
    await dialog.getByLabel("Period reference").fill("Negative line");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.getByText("Add at least one expense.")).toBeVisible();

    await dialog.getByRole("button", { name: "Add expense" }).click();
    await dialog.getByLabel("Label", { exact: true }).fill("Refund");
    await dialog.getByLabel("Amount", { exact: true }).fill("-3");
    await expect(dialog.getByText("Use 0 or more. An expense cannot be negative.")).toBeVisible();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(dialog.getByText("Add at least one expense.")).toHaveCount(0);
    await expect(dialog.getByText(/^Review the highlighted expenses/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("negative-expense.png") });
  });

  test("tells what counts already from what is dated later", async ({ page }, info) => {
    const now = Date.now();
    for (const [amount, at] of [
      ["125.5", now - HOUR],
      ["3.4", now + 60_000 * 30],
    ] as const) {
      await create(page.request, "/api/v1/expense-periods", {
        currency: "CHF",
        reference: `Ledger ${amount} ${now}`,
        starts_at: iso(now - 24 * HOUR),
        ends_at: iso(now + 24 * HOUR),
        effective_at: iso(at),
        lines: [
          {
            source: "manual",
            scope: "period",
            line: { kind: "fixed", category: "overhead", label: "Rent", amount },
          },
        ],
      });
    }

    await page.goto("/statistics?tab=costs&view=expenses");
    await collapseNavigationSidebar(page);
    await expect(page.getByText("CHF 128.90").first()).toBeVisible();
    const split = /CHF 125\.50 counted up to .* CHF 3\.40 dated later$/;
    await expect(page.getByRole("button", { name: split }).first()).toBeVisible();
    await page.screenshot({ path: info.outputPath("ledger-split.png") });
  });

  test("keeps a lot draft until the person decides", async ({ page }, info) => {
    const reference = `Lot draft ${Date.now()}`;
    await page.goto("/home");
    await collapseNavigationSidebar(page);
    await page.getByRole("link", { name: "Statistics", exact: true }).click();
    await page.getByRole("tab", { name: "Costs", exact: true }).click();
    await page.getByRole("tab", { name: "Production lots" }).click();
    await page.getByRole("button", { name: "New lot" }).first().click();
    await page.getByLabel("Lot reference").fill(reference);
    await page.getByRole("tab", { name: "Overview" }).click();

    const leaving = page.getByRole("dialog", { name: "Save your changes before leaving?" });
    await expect(leaving).toBeVisible();
    await page.screenshot({ path: info.outputPath("lot-leave.png") });
    await leaving.getByRole("button", { name: "Keep editing" }).click();
    await expect(page.getByLabel("Lot reference")).toHaveValue(reference);

    await page.goBack();
    await expect(leaving).toBeVisible();
    await leaving.getByRole("button", { name: "Discard changes" }).click();
    await expect(leaving).toHaveCount(0);
    await expect(page).toHaveURL(/\/statistics$/);
  });
});

test.describe("Scope of the figures", () => {
  test("counts the entries the Library lists", async ({ page }, info) => {
    const stamp = Date.now();
    const { model } = await aModel(page, `Scope clip ${stamp}`);
    const set = await create(page.request, "/api/v1/multipart-models", {
      name: `Scope set ${stamp}`,
    });
    const growth = await (await page.request.get("/api/v1/models/stats/growth?weeks=12")).json();
    const entries = growth.model_count + growth.multipart_model_count;

    await page.goto("/home");
    await collapseNavigationSidebar(page);
    const library = page.getByRole("region", { name: "Library", exact: true });
    const all = library.getByRole("link", { name: `${entries} In the Library` });
    await expect(all).toBeVisible();
    await expect(page.getByText(new RegExp(`In the Library: ${entries}$`))).toBeVisible();
    await page.screenshot({ path: info.outputPath("home-library.png") });
    const listed = page.waitForResponse((response) =>
      new URL(response.url()).pathname.endsWith("/models/browse"),
    );
    await all.click();
    expect((await (await listed).json()).total).toBe(entries);
    await expect(page).toHaveURL(/scope=all/);

    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
    expect((await page.request.delete(`/api/v1/multipart-models/${set.id}`)).ok()).toBe(true);
  });

  test("says that recorded sizes are not disk space", async ({ page }, info) => {
    await page.goto("/settings");
    await collapseNavigationSidebar(page);
    await expect(page.getByText("Recorded storage")).toBeVisible();
    await expect(page.getByText(/ stored objects, by their recorded size$/)).toBeVisible();
    await expect(page.getByText(/ recorded for library files$/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("overview-storage.png") });

    await page.goto("/settings?section=storage");
    await page.getByRole("tab", { name: "Usage" }).click();
    await expect(
      page.getByText(
        "Recorded sizes. The disk space these files take up is not measured separately.",
      ),
    ).toBeVisible();
    await expect(page.getByText("Measured on the disk")).toBeVisible();
    const disk = page.getByText("Used on the disk, other data included").locator("..");
    await expect(disk).toContainText(/\d+(\.\d+)? [GT]B of \d+(\.\d+)? [GT]B/);
    await expect(page.getByText("Recorded for library files")).toBeVisible();
    await expect(page.getByText("model_cover")).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("storage-panel.png"), fullPage: true });
  });

  test("accounts for the prints of a Model in the trash", async ({ page }, info) => {
    const { model, file } = await aModel(page, `Left out ${Date.now()}`);
    const job = await page.request.post(`/api/v1/models/${model}/print-jobs`, {
      data: { file_id: file, printer_name: "Bench", state: "completed" },
    });
    expect(job.ok(), await job.text()).toBe(true);
    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);

    await page.goto("/statistics?tab=overview&range=7d");
    await collapseNavigationSidebar(page);
    await expect(page.getByText(/^Not counted here, Model in the trash: [1-9]/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("left-out.png") });
    await page.getByRole("link", { name: "Compare in the cost report" }).first().click();
    await expect(page).toHaveURL(/tab=costs/);
    await expect(page.getByRole("heading", { name: "Cost report", exact: true })).toBeVisible();
    await page.screenshot({ path: info.outputPath("left-out-report.png") });
  });

  test("keeps the receipt of a print whose Model is gone", async ({ page }, info) => {
    const name = `Purged ${Date.now()}`;
    const { model, file } = await aModel(page, name);
    const printer = await emulatedPrinter(page.request, name);
    const started = await page.request.post(`/api/v1/printers/${printer}/send`, {
      data: { file_id: file, start_print: true },
    });
    expect(started.ok(), await started.text()).toBe(true);
    const { id: job } = await started.json();
    expect((await page.request.post(`/api/v1/printers/${printer}/cancel`)).ok()).toBe(true);
    await expect
      .poll(async () => {
        const jobs = await (await page.request.get(`/api/v1/printers/${printer}/jobs`)).json();
        return jobs.find((row: { id: number }) => row.id === job)?.state;
      })
      .toBe("cancelled");
    await page.goto("/statistics?tab=costs&view=reports&report=records&range=7d");
    await collapseNavigationSidebar(page);
    const attempt = page.getByRole("button", { name: new RegExp(`Job #${job}\\b`) });
    await expect(attempt).toBeVisible();
    const number = /^Attempt #\d+/.exec((await attempt.textContent())!)![0];
    await recordReceipt(page.request, job);

    expect((await page.request.delete(`/api/v1/models/${model}`)).ok()).toBe(true);
    const purged = await page.request.delete(`/api/v1/models/${model}/purge`);
    expect(purged.ok(), await purged.text()).toBe(true);
    await page.reload();
    await page.getByRole("button", { name: new RegExp(`^${number}\\b`) }).click();
    await expect(page.getByText(/^The print was deleted\. Its saved receipt/)).toBeVisible();
    await page.screenshot({ path: info.outputPath("deleted-print-receipt.png") });
    expect((await page.request.delete(`/api/v1/printers/${printer}`)).ok()).toBe(true);
  });
});

test.describe("Report period", () => {
  test.use({ timezoneId: "America/Los_Angeles" });

  test("opens a dashboard cost on the same report", async ({ page }, info) => {
    const board = await page.request.post("/api/v1/analytics/dashboards", {
      data: {
        name: `Seven days ${Date.now()}`,
        panels: [
          {
            id: "made",
            kind: "cost_report",
            metric: "manufacturing",
            scope: "global",
            days: 7,
            currency: "EUR",
            timezone: "Europe/Madrid",
          },
        ],
      },
    });
    expect(board.status(), await board.text()).toBe(201);
    const { id } = await board.json();
    await page.goto(`/statistics?tab=dashboards&dashboard=${id}`);
    await collapseNavigationSidebar(page);
    await page.getByRole("link", { name: "Open report" }).click();
    const opened = new URL(page.url()).searchParams;
    expect(Date.parse(opened.get("reportEnd")!) - Date.parse(opened.get("reportStart")!)).toBe(
      7 * 24 * HOUR,
    );
    expect(opened.get("currency")).toBe("EUR");
    expect(opened.get("reportZone")).toBe("Europe/Madrid");

    const reread = page.waitForRequest((request) => {
      const { pathname, searchParams } = new URL(request.url());
      return (
        pathname === "/api/v1/cost-reports" &&
        searchParams.get("start") === opened.get("reportStart") &&
        searchParams.get("end") === opened.get("reportEnd")
      );
    });
    await page.reload();
    await reread;
    await expect(page.getByRole("tab", { name: "Trends" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await page.screenshot({ path: info.outputPath("report-from-dashboard.png") });

    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    await expect(page.getByText(/^The cost report covers /)).toBeVisible();
    await page.screenshot({ path: info.outputPath("range-note.png") });
    await page.getByRole("link", { name: "Back to the report" }).click();
    expect(new URL(page.url()).searchParams.get("reportStart")).toBe(opened.get("reportStart"));
    const removed = await page.request.delete(`/api/v1/analytics/dashboards/${id}`);
    expect(removed.status()).toBe(204);
  });

  test("shares its dates with the other tabs", async ({ page }, info) => {
    await page.goto("/statistics?range=custom&from=2025-11-12&to=2025-11-15");
    await collapseNavigationSidebar(page);
    const range = page.getByRole("button", { name: /^Time range/ });
    await expect(range).toHaveAccessibleName(/Nov 12, 2025.*Nov 15, 2025/);
    const read = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/v1/cost-reports",
    );
    await page.getByRole("tab", { name: "Costs", exact: true }).click();
    const { searchParams } = new URL((await read).url());
    expect(searchParams.get("start")).toBe("2025-11-12T08:00:00.000Z");
    expect(searchParams.get("end")).toBe("2025-11-16T08:00:00.000Z");
    const period = page.getByRole("button", { name: /Nov 12, 2025.*Nov 15, 2025/ });
    await period.click();
    const picker = page.getByRole("dialog", { name: "Report period" });
    await picker.getByRole("button", { name: "Last month" }).click();
    await picker.getByRole("button", { name: "Apply" }).click();
    const shown = page.getByRole("button", { name: /–.*(USD|EUR)/ });
    await expect(shown).not.toContainText("2025");
    await page.reload();
    const dates = /\w+ \d+, \d{4} – \w+ \d+, \d{4}/.exec((await shown.textContent())!)![0];
    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    await expect(range).toContainText(dates);
    await page.screenshot({ path: info.outputPath("shared-dates.png") });
    await page.goBack();
    await expect(shown).toContainText(dates);
  });

  test("covers 93 local dates across the clock change", async ({ page }, info) => {
    const address = "/statistics?tab=costs&view=reports&currency=EUR";
    await page.goto(`${address}&reportFrom=2025-09-29&through=2025-12-30`);
    await collapseNavigationSidebar(page);
    const period = page.getByRole("button", { name: /–.*EUR/ });
    await expect(period).toContainText("Sep 29");
    await page.screenshot({ path: info.outputPath("report-93.png") });

    await page.getByRole("tab", { name: "Overview", exact: true }).click();
    await page.goBack();
    await expect(period).toContainText("Sep 29");
    await page.reload();
    await expect(period).toContainText("Dec 30");
  });
});

test.describe("Settings that move while they are edited", () => {
  test("saves the Spoolman address after switching it on", async ({ page }, info) => {
    await page.goto("/settings?section=spoolman");
    await collapseNavigationSidebar(page);
    const enable = page.getByRole("switch", { name: "Enable Spoolman integration" });
    const address = page.getByPlaceholder("http://spoolman.local:7912");
    await address.fill("http://spoolman.example:7912");
    await enable.click();
    await expect(enable).toBeChecked();
    await expect(address).toHaveValue("http://spoolman.example:7912");
    const saved = page.waitForResponse(
      (response) => response.url().endsWith("/spoolman") && response.request().method() === "PUT",
    );
    await page.getByRole("button", { name: "Save", exact: true }).click();
    expect((await saved).status()).toBe(200);
    await page.screenshot({ path: info.outputPath("spoolman-saved.png") });
    await enable.click();
    await expect(enable).not.toBeChecked();
  });

  test("leaves the open configuration file out of other tabs", async ({ page }, info) => {
    const id = await emulatedPrinter(page.request, `Config tabs ${Date.now()}`);
    const file = "includes/disposable.cfg";
    await page.goto(`/printers/${id}?${new URLSearchParams({ tab: "config", file })}`);
    await collapseNavigationSidebar(page);
    const files = page.getByRole("tab", { name: "Files" }).first();
    await files.click();
    await expect(files).toHaveAttribute("aria-selected", "true");
    expect(new URL(page.url()).searchParams.get("file")).toBeNull();
    await page.goBack();
    expect(new URL(page.url()).searchParams.get("file")).toBe(file);
    await page.screenshot({ path: info.outputPath("config-file.png") });
    expect((await page.request.delete(`/api/v1/printers/${id}`)).ok()).toBe(true);
  });
});
