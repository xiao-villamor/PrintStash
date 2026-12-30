/** Verifies saved per-piece costs using real profiles, print history and pricing templates. */
import { DESKTOP_CHROMIUM } from "../playwright-desktop";
import { PIXEL_9 } from "../playwright-mobile";
import { ADMIN, authBundleFor, expect, test } from "./helpers";
import {
  clickModelAction,
  collapseNavigationSidebar,
  gcodeFor,
  openModelPage,
  uploadModel,
} from "./util";

test.use({ actionTimeout: 15_000 });

test.describe("production costing", () => {
  test("persists a per-piece estimate through reload", async ({ page }, testInfo) => {
    const stamp = Date.now();
    const name = `costing-${stamp}`;
    const api = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}/api/v1`;
    const moonraker = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;
    const { token } = await authBundleFor(ADMIN.username, ADMIN.password);
    const headers = { Authorization: `Bearer ${token}` };

    // Configure material cost from the purchase receipt.
    await page.goto("/");
    await collapseNavigationSidebar(page);
    await page.goto("/profiles");
    await page.getByRole("button", { name: "New filament preset" }).click();
    const create = page.getByRole("form", { name: "Create filament preset" });
    await create.getByLabel("Name", { exact: true }).fill(`PLA ${stamp}`);
    await create.getByLabel(/Spool price/).fill("10");
    await create.getByLabel("Net filament weight (g)").fill("0");
    await expect(create.getByRole("button", { name: "Use calculated cost per kg" })).toBeDisabled();
    await create.getByLabel("Net filament weight (g)").fill("500");
    await create.getByRole("button", { name: "Use calculated cost per kg" }).click();
    await expect(create.getByLabel(/Cost per kg/)).toHaveValue("20");
    const filamentWrite = page.waitForResponse(
      (response) =>
        response.url().endsWith("/filament-profiles") && response.request().method() === "POST",
    );
    await page
      .getByRole("dialog", { name: "New filament preset" })
      .getByRole("button", { name: "Add preset" })
      .click();
    const filamentReceipt = await filamentWrite;
    expect(filamentReceipt.status()).toBe(201);
    const filament: { id: number } = await filamentReceipt.json();

    const printerPresetResponse = await page.request.post(`${api}/printer-profiles`, {
      headers,
      data: { name },
    });
    expect(printerPresetResponse.status()).toBe(201);
    const preset: { id: number } = await printerPresetResponse.json();
    await page.reload();
    await page.getByRole("tab", { name: /Printers/ }).click();
    await page
      .getByRole("region", { name: `Preset: ${name}`, exact: true })
      .getByRole("button")
      .click();
    await page.getByRole("button", { name: `Edit preset ${name}` }).click();
    const editor = page.getByRole("dialog", { name: "Edit printer preset" });
    await editor.getByLabel(/Purchase cost/).fill("500");
    await editor.getByLabel("Expected lifetime (print hours)").fill("1000");
    await editor.getByLabel(/Maintenance over lifetime/).fill("100");
    await editor.getByLabel("Average power (W)").fill("200");
    await editor.getByLabel(/Electricity per kWh/).fill("0.25");
    await editor.getByLabel(/Additional cost per print hour/).fill("1");
    await editor.getByLabel("Print failure rate (%)").fill("20");
    const expenseWrite = page.waitForResponse(
      (response) =>
        response.url().endsWith(`/printer-profiles/${preset.id}`) &&
        response.request().method() === "PATCH",
    );
    await editor.getByRole("button", { name: "Close", exact: true }).click();
    const expenseReceipt = await expenseWrite;
    expect(expenseReceipt.ok()).toBe(true);
    expect((await expenseReceipt.json()).expenses).toMatchObject({
      acquisition_cost: 500,
      lifetime_hours: 1000,
      lifetime_maintenance: 100,
      power_watts: 200,
      electricity_per_kwh: 0.25,
      extra_per_hour: 1,
      failure_rate_percent: 20,
    });

    // Produce and import a real Moonraker history record from the emulator.
    const gcode = [
      gcodeFor(name),
      `; filament_vendor = PLA ${stamp}`,
      "; filament_type = PLA",
      `; printer_model = ${name}`,
    ].join("\n");
    await uploadModel(page, name, {
      gcodeFile: { name: `${name}.gcode`, mimeType: "text/plain", buffer: Buffer.from(gcode) },
    });
    await openModelPage(page, name);
    const modelPath = new URL(page.url()).pathname;
    const filename = `${name}.gcode`;
    const started = await page.request.post(`${moonraker}/server/files/upload`, {
      multipart: {
        print: "true",
        file: { name: filename, mimeType: "text/plain", buffer: Buffer.from(gcodeFor(name)) },
      },
    });
    expect(started.ok()).toBe(true);
    await expect
      .poll(async () => {
        await page.request.get(`${moonraker}/printer/objects/query?print_stats`);
        const history = await page.request.get(`${moonraker}/server/history/list`);
        const payload: { result: { jobs: { filename: string; status: string }[] } } =
          await history.json();
        return payload.result.jobs.find((job) => job.filename === filename)?.status;
      })
      .toBe("completed");
    const printerResponse = await page.request.post(`${api}/printers`, {
      headers,
      data: {
        name: `Machine ${name}`,
        moonraker_url: moonraker,
        provider: "moonraker",
        cost_profile_id: preset.id,
      },
    });
    expect(printerResponse.status()).toBe(201);
    const printer: { id: number } = await printerResponse.json();
    const imported = await page.request.post(
      `${api}${modelPath}/print-jobs/import-printer/${printer.id}`,
      { headers },
    );
    expect(imported.ok()).toBe(true);
    expect(await imported.json()).toEqual(
      expect.arrayContaining([expect.objectContaining({ imported: true })]),
    );

    await page.goto("/profiles?tab=pricing");
    await page.getByRole("button", { name: "New template", exact: true }).click();
    const template = page.getByRole("dialog", { name: "New pricing template", exact: true });
    await template.getByLabel("Name", { exact: true }).fill(name);
    await template.getByLabel("Profit margin (%)").fill("20");
    await template.getByLabel("Tax (%)").fill("10");
    await template.getByRole("button", { name: "Save template", exact: true }).click();
    await expect(template).toHaveCount(0);
    const templateRow = page
      .getByRole("table", { name: "Pricing templates", exact: true })
      .getByRole("row", { name, exact: true });
    await expect(templateRow).toBeVisible();

    const configUrl = `${api}/config`;
    const originalConfig = await page.request.get(configUrl, { headers });
    expect(originalConfig.ok()).toBe(true);
    const originalPricing = (await originalConfig.json()).pricing_defaults;
    async function restorePricing() {
      const current = await page.request.get(configUrl, { headers });
      const pricing = (await current.json()).pricing_defaults;
      if (
        pricing.margin_percent === originalPricing.margin_percent &&
        pricing.tax_percent === originalPricing.tax_percent
      )
        return;
      const restored = await page.request.put(configUrl, {
        headers: {
          ...headers,
          "If-Match": current.headers()["etag"],
          "X-PrintStash-Edit-Contract": "conditional-v1",
        },
        data: { pricing_defaults: originalPricing },
      });
      expect(restored.ok()).toBe(true);
    }

    try {
      const defaultsWrite = page.waitForResponse(
        (response) => response.url().endsWith("/config") && response.request().method() === "PUT",
      );
      await templateRow
        .getByRole("button", { name: `Make ${name} the default`, exact: true })
        .click();
      expect((await defaultsWrite).ok()).toBe(true);
      await page.reload();
      await expect(templateRow.getByText("Default", { exact: true })).toBeVisible();

      await page.goto(`${modelPath}?tab=costing`);
      const form = page.getByRole("form", { name: "Production estimate" });
      const saveEstimate = form.getByRole("button", { name: "Save estimate" });
      await expect(saveEstimate).toBeEnabled();
      await expect(form.getByRole("button", { name: "Save pricing template" })).toHaveCount(0);
      await expect(form.getByLabel("Tax (%)")).toHaveCount(0);
      await expect(form.getByLabel("Profit margin (%)")).toHaveCount(0);
      await expect(form.getByLabel("Pricing template", { exact: true })).toHaveCount(0);
      await expect(form.getByLabel("Cost per piece").getByText("Tax (10%)")).toBeVisible();
      await form.getByRole("button", { name: "Edit inputs" }).click();
      const time = form.getByLabel("Estimated time per copy");
      const grams = form.getByLabel("Filament per copy");
      await expect(time).toHaveValue("30.2");
      await expect(grams).toHaveValue("6.8");
      await expect(form.getByLabel(/Cost per kg/)).toHaveValue("20");
      const printerChoice = form.getByLabel("Printer or cost profile");
      await expect(printerChoice).toHaveValue(`printer-${printer.id}`);
      await expect(form.getByLabel("Filament preset or spool")).toHaveValue(
        `preset-${filament.id}`,
      );
      await expect(page.getByRole("heading", { name: "Production cost preview" })).toBeVisible();
      await time.fill("20");
      await grams.fill("1");
      await form.getByRole("button", { name: /Use latest print measurements/ }).click();
      await expect(time).toHaveValue("10");
      await expect(grams).toHaveValue("3.58");
      await form.getByLabel("Pieces per print").fill("2");
      await time.fill("120");
      await form.getByLabel("Filament per copy").fill("100");

      const saveResponse = page.waitForResponse(
        (response) =>
          response.url().endsWith("/production-cost") && response.request().method() === "PUT",
      );
      await saveEstimate.click();
      const saved = await saveResponse;
      expect(saved.ok()).toBe(true);
      const savedEstimate = await saved.json();
      expect(savedEstimate.costs).toMatchObject({
        reprints: 0.6625,
        production: 3.3125,
        profit: 0.8281,
        tax: 0.4141,
        final_price: 4.5547,
      });
      expect(savedEstimate.estimate.pricing).toEqual({ margin_percent: 20, tax_percent: 10 });
      expect(savedEstimate.estimate.printer.name).toBe(`Machine ${name}`);
      const cost = page.getByLabel("Cost per piece");
      const finalPrice = cost.getByText("4.55 USD", { exact: true });
      await expect(finalPrice).toBeVisible();
      await page.setViewportSize(PIXEL_9.viewport);
      await page.reload();
      await expect(printerChoice).toHaveValue(`printer-${printer.id}`);
      await finalPrice.scrollIntoViewIfNeeded();
      await expect(finalPrice).toBeInViewport({ ratio: 1 });
      await expect(cost.getByText("3.31 USD to make · 0.83 USD profit per piece")).toBeVisible();
      await expect(cost.getByText("Tax (10%)")).toBeVisible();
      await expect(cost.getByText("0.41 USD", { exact: true })).toBeVisible();
      await expect(cost.getByText("Expected reprints")).toBeVisible();
      const legend = cost
        .getByText("Additional hourly costs", { exact: true })
        .locator("xpath=../..");
      await expect(legend.getByText("1.00 USD", { exact: true })).toBeVisible();
      await expect(legend.getByText("30%")).toBeVisible();
      expect(
        await cost.evaluate((breakdown) => breakdown.scrollWidth <= breakdown.clientWidth),
      ).toBe(true);
      const segmentColors = await cost
        .locator(".h-3 > span")
        .evaluateAll((segments) =>
          segments.map((segment) => getComputedStyle(segment).backgroundColor),
        );
      expect(new Set(segmentColors).size).toBe(6);
      await cost.screenshot({ path: testInfo.outputPath("costing-breakdown.png") });

      await page.setViewportSize(DESKTOP_CHROMIUM.viewport);
      await expect(form.getByLabel("Filament per copy")).toHaveValue("100");
      await form.getByRole("link", { name: "Manage profiles" }).click();
      await page.getByRole("tab", { name: "Pricing", exact: true }).click();
      await templateRow
        .getByRole("button", { name: `More actions for ${name}`, exact: true })
        .click();
      await page.getByRole("menuitem", { name: "Delete", exact: true }).click();
      await page
        .getByRole("dialog", { name: "Delete pricing template?" })
        .getByRole("button", { name: "Delete template" })
        .click();
      await expect(templateRow).toHaveCount(0);
      await restorePricing();
      await page.goto(`${modelPath}?tab=costing`);
      await expect(finalPrice).toBeVisible();

      await clickModelAction(page, "Delete model");
      await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
      expect((await page.request.delete(`${api}/printers/${printer.id}`, { headers })).ok()).toBe(
        true,
      );
      expect(
        (await page.request.delete(`${api}/filament-profiles/${filament.id}`, { headers })).ok(),
      ).toBe(true);
      expect(
        (await page.request.delete(`${api}/printer-profiles/${preset.id}`, { headers })).ok(),
      ).toBe(true);
    } finally {
      await restorePricing();
    }
  });
  test("records a stopped print using the assigned cost profile", async ({ page }, testInfo) => {
    const name = `connected-cost-${Date.now()}`;
    const moonraker = `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`;
    const profileResponse = await page.request.post("/api/v1/printer-profiles", {
      data: {
        name,
        expenses: {
          acquisition_cost: 500,
          lifetime_hours: 1000,
          lifetime_maintenance: 100,
          power_watts: 200,
          electricity_per_kwh: 0.25,
          extra_per_hour: 1,
        },
      },
    });
    expect(profileResponse.ok()).toBe(true);
    const profile: { id: number } = await profileResponse.json();
    const printerResponse = await page.request.post("/api/v1/printers", {
      data: { name, moonraker_url: moonraker, provider: "moonraker" },
    });
    expect(printerResponse.ok()).toBe(true);
    const printer: { id: number } = await printerResponse.json();
    const printerPath = `/printers/${printer.id}`;
    const api = `/api/v1${printerPath}`;
    let modelPath: string | undefined;
    try {
      await page.goto(`${printerPath}?tab=settings`);
      await collapseNavigationSidebar(page);
      const picker = page.getByRole("combobox", { name: "Cost profile" });
      await picker.selectOption(String(profile.id));
      await page.getByRole("button", { name: "Save changes", exact: true }).click();
      await expect(page.getByText("Printer settings saved", { exact: true })).toBeVisible();
      await page.reload();
      await expect(picker).toBeEnabled();
      await expect(picker).toHaveValue(String(profile.id));
      await page.screenshot({ path: testInfo.outputPath("assigned-cost-profile.png") });

      await uploadModel(page, name);
      await openModelPage(page, name);
      modelPath = new URL(page.url()).pathname;
      await page.getByRole("tab", { name: /^Print\b/ }).click();
      await expect(page.getByRole("button", { name: "Prepare print", exact: true })).toBeEnabled();
      const revision = async () => {
        const response = await page.request.get(`/api/v1${modelPath}`);
        expect(response.ok()).toBe(true);
        return (await response.json()).files[0];
      };
      await expect.poll(async () => (await revision()).metadata?.estimated_time_s).toBe(1812);
      const file = await revision();
      const started = await page.request.post(`${api}/send`, {
        data: { file_id: file.id, start_print: true },
      });
      expect(started.ok(), await started.text()).toBe(true);
      const job = await started.json();
      expect(job.production_cost).toMatchObject({ estimated: true, machine: 0.8305 });
      expect((await page.request.post(`${moonraker}/printer/print/pause`)).ok()).toBe(true);
      expect((await page.request.post(`${api}/cancel`)).ok()).toBe(true);
      await expect
        .poll(async () => {
          const history = await (await page.request.get(`${api}/jobs`)).json();
          return history.find((row: { id: number }) => row.id === job.id)?.state;
        })
        .toBe("cancelled");

      await page.goto(`${printerPath}?tab=jobs`);
      const row = page.getByRole("row").filter({ hasText: `Run #${job.id}` });
      await expect(row).toContainText("Cancelled");
      await expect(row).toContainText(/partial cost/i);
      await page.screenshot({ path: testInfo.outputPath("stopped-print-cost.png") });
    } finally {
      if (modelPath) await page.request.delete(`/api/v1${modelPath}`);
      await page.request.delete(api);
      await page.request.delete(`/api/v1/printer-profiles/${profile.id}`);
    }
  });
  test("assigns an existing profile with missing operating costs", async ({ page }, testInfo) => {
    const name = `Workshop P1S ${Date.now()}`;
    const createProfile = await page.request.post("/api/v1/printer-profiles", {
      data: { name, printer_model: "Bambu Lab P1S", nozzle_diameter_mm: 0.4 },
    });
    expect(createProfile.ok()).toBe(true);
    const profile: { id: number } = await createProfile.json();
    const createPrinter = await page.request.post("/api/v1/printers", {
      data: {
        name,
        model_name: "Bambu Lab P1S",
        moonraker_url: `http://127.0.0.1:${process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530}`,
      },
    });
    expect(createPrinter.ok()).toBe(true);
    const printer: { id: number } = await createPrinter.json();
    let opened: typeof page | undefined;

    try {
      await page.emulateMedia({ colorScheme: "dark" });
      await page.goto("/printers");
      await collapseNavigationSidebar(page);
      const card = page.getByRole("link", { name: new RegExp(name) });
      await page.getByRole("tab", { name: "Fleet", exact: true }).click();
      await page.getByRole("article").filter({ has: card }).click({ button: "right" });
      await page.getByRole("menuitem", { name: "Edit connection", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Edit printer connection" });
      const picker = dialog.getByRole("combobox", { name: "Cost profile" });
      await picker.selectOption(String(profile.id));
      await expect(
        dialog.getByText("Add operating costs to this profile to start tracking machine costs."),
      ).toBeVisible();
      await dialog.screenshot({ path: testInfo.outputPath("printer-settings-before-costs.png") });
      await dialog.getByRole("button", { name: "Save changes" }).click();
      await expect(dialog).toBeHidden();
      const receipt = await page.request.get(`/api/v1/printers/${printer.id}`);
      expect((await receipt.json()).cost_profile_id).toBe(profile.id);

      await page.getByRole("article").filter({ has: card }).click({ button: "right" });
      await page.getByRole("menuitem", { name: "Edit connection", exact: true }).click();
      await expect(picker).toHaveValue(String(profile.id));
      const catalogTab = page.waitForEvent("popup");
      await dialog.getByRole("link", { name: "Manage profiles" }).click();
      opened = await catalogTab;
      await opened.emulateMedia({ colorScheme: "dark" });
      await collapseNavigationSidebar(opened);
      const details = opened
        .getByRole("complementary")
        .filter({ has: opened.getByRole("heading", { name }) });
      await expect(details.getByText("Cost not configured")).toBeVisible();
      await expect(
        details.getByRole("region", { name: "Assigned printers" }).getByRole("link", { name }),
      ).toHaveAttribute("href", `/printers/${printer.id}?tab=settings`);
      await details.getByRole("button", { name: "Set operating costs" }).click();
      const editor = opened.getByRole("dialog", { name: "Edit printer preset" });
      const purchase = editor.getByLabel(/Purchase cost/);
      await expect(purchase).toBeFocused();
      await purchase.fill("500");
      await editor.getByLabel("Expected lifetime (print hours)").fill("1000");
      await editor.getByRole("button", { name: "Close", exact: true }).click();
      const hourlyCost = details.getByRole("status", { name: "Machine cost per print hour" });
      await expect(hourlyCost).toHaveText("0.50 USD");
      await opened.setViewportSize(PIXEL_9.viewport);
      await opened.reload();
      await expect(hourlyCost).toHaveText("0.50 USD");
      await hourlyCost.scrollIntoViewIfNeeded();
      await expect(hourlyCost).toBeInViewport({ ratio: 1 });
      await opened.screenshot({ path: testInfo.outputPath("profiles-after.png") });
      await opened.close();
      opened = undefined;

      await page.bringToFront();
      await expect(
        dialog.getByText("This profile supplies machine costs for new prints."),
      ).toBeVisible();
      await dialog.screenshot({ path: testInfo.outputPath("printer-settings-after.png") });
    } finally {
      await opened?.close();
      await page.request.delete(`/api/v1/printers/${printer.id}`);
      await page.request.delete(`/api/v1/printer-profiles/${profile.id}`);
    }
  });
});
