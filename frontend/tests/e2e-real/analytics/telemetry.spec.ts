/** A printer's real sampled readings remain available through shareable telemetry ranges. */
import type { TelemetrySeries } from "../../../src/lib/api/analytics";
import { test, expect } from "../helpers";
import { collapseNavigationSidebar, ingestModelFixture } from "../util";

const port = Number(process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530);

test.describe("Printer telemetry history", () => {
  test("opens saved readings at a shareable range", async ({ page }, testInfo) => {
    const name = `e2e-telemetry-${Date.now()}`;
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Add printer", exact: true }).click();
    const setup = page.getByRole("dialog", { name: "Add printer", exact: true });
    await setup.getByLabel("Printer name", { exact: true }).fill(name);
    await setup
      .getByRole("textbox", { name: "Moonraker URL", exact: true })
      .fill(`http://127.0.0.1:${port}`);
    await setup.getByRole("button", { name: "Add printer", exact: true }).click();
    await page.getByRole("link", { name, exact: true }).click();
    await expect(page).toHaveURL(/\/printers\/\d+$/);
    const path = new URL(page.url()).pathname;
    const printerId = path.split("/").at(-1);

    try {
      await expect(async () => {
        const to = new Date();
        const from = new Date(to.getTime() - 15 * 60_000);
        const query = new URLSearchParams({
          printer_id: String(printerId),
          series: "nozzle",
          from: from.toISOString(),
          to: to.toISOString(),
        });
        const response = await page.request.get(`/api/v1/analytics/series?${query}`);
        expect(response.ok()).toBe(true);
        const body: { series?: { nozzle?: { n: number[] } } } = await response.json();
        expect(body.series?.nozzle?.n.some((count) => count > 0)).toBe(true);
      }).toPass({ timeout: 45_000 });

      await page.getByRole("tab", { name: "Telemetry", exact: true }).click();
      const telemetry = page.getByRole("region", { name: "Telemetry", exact: true });
      const range = telemetry.getByRole("radiogroup", { name: "Range", exact: true });
      await expect(range.getByRole("radio", { name: "15m", exact: true })).toBeChecked();
      await range.getByRole("radio", { name: "1h", exact: true }).click();
      await expect(page).toHaveURL(/range=1h/);
      await page.reload();
      await expect(range.getByRole("radio", { name: "1h", exact: true })).toBeChecked();
      const disclosure = telemetry.getByRole("button", { name: "View data table", exact: true });
      await expect(disclosure).toHaveAttribute("aria-expanded", "false");
      await disclosure.press("Enter");
      await expect(disclosure).toHaveAttribute("aria-expanded", "true");
      const table = telemetry.getByRole("table", { name: "Telemetry data" });
      await expect(table.getByRole("cell", { name: "25", exact: true }).first()).toBeVisible();
      await expect(telemetry.getByRole("figure", { name: "Printer state" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
        1920,
      );
      await page.screenshot({ path: testInfo.outputPath("printer-telemetry.png") });
      const temperatures = telemetry.getByRole("figure", { name: "Temperatures", exact: true });
      const plot = await temperatures.boundingBox();
      if (!plot) throw new Error("Temperature chart has no plot");
      const y = plot.y + plot.height / 2;
      await page.mouse.move(plot.x + plot.width / 4, y);
      await page.mouse.down();
      await page.mouse.move(plot.x + (plot.width * 3) / 4, y, { steps: 8 });
      await page.mouse.up();
      await expect(page).toHaveURL(/[?&]from=.*[&]to=/);
      await telemetry.getByRole("button", { name: "Reset zoom" }).click();
      await expect(page).not.toHaveURL(/[?&](from|to)=/);
      await expect(range.getByRole("radio", { name: "1h", exact: true })).toBeChecked();
    } finally {
      expect((await page.request.delete(`/api/v1${path}`)).ok()).toBe(true);
    }
  });

  test("keeps live print telemetry available in completed history", async ({ page }) => {
    const sampling = await page.request.get("/api/v1/analytics/telemetry/sampling");
    expect(await sampling.json()).toMatchObject({ enabled: true, interval: "5s", available: true });
    const name = `e2e-live-telemetry-${Date.now()}`;
    const model = `${name}-model`;
    await ingestModelFixture(page, model, "gcode");
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Add printer", exact: true }).click();
    const setup = page.getByRole("dialog", { name: "Add printer", exact: true });
    await setup.getByLabel("Printer name", { exact: true }).fill(name);
    await setup
      .getByRole("textbox", { name: "Moonraker URL", exact: true })
      .fill(`http://127.0.0.1:${port}`);
    await setup.getByRole("button", { name: "Add printer", exact: true }).click();
    await page.getByRole("link", { name, exact: true }).click();
    const current = page.getByRole("region", { name: "Current job" });
    await expect(current.getByText("No active print")).toBeVisible();
    const path = new URL(page.url()).pathname;
    const printerId = path.split("/").at(-1);

    try {
      await current.getByRole("button", { name: "Add to queue" }).click();
      const addJob = page.getByRole("dialog", { name: "Add to queue" });
      await addJob.getByRole("button", { name: "Model", exact: true }).click();
      const picker = page.getByRole("dialog", { name: "Model", exact: true });
      await picker.getByRole("button", { name: model }).click();
      await picker.getByRole("button", { name: /Revision 1/ }).click();
      await addJob.getByText("Allow material or nozzle mismatch", { exact: true }).click();
      const queued = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/fleet/queue") && response.request().method() === "POST",
      );
      await addJob.getByRole("button", { name: "Add to queue" }).click();
      const receipt = await queued;
      expect(receipt.ok()).toBe(true);
      const print: { id: number } = await receipt.json();
      await expect(current.getByRole("button", { name: "Pause" })).toBeEnabled();

      await page.getByRole("tab", { name: "Telemetry", exact: true }).click();
      const telemetry = page.getByRole("region", { name: "Telemetry", exact: true });
      const thisPrint = telemetry.getByRole("radio", { name: "This print", exact: true });
      await expect(thisPrint).toBeVisible();
      const jobSeries = (url: URL) =>
        url.pathname === "/api/v1/analytics/series" &&
        url.searchParams.get("printer_id") === printerId &&
        url.searchParams.get("job_id") === String(print.id);
      const [initial] = await Promise.all([
        page.waitForResponse((response) => {
          const url = new URL(response.url());
          return jobSeries(url) && !url.searchParams.has("since");
        }),
        thisPrint.click(),
      ]);
      expect(initial.ok()).toBe(true);
      const baseline: TelemetrySeries = await initial.json();
      expect(baseline.job).toMatchObject({ id: print.id, finished_at: null });
      const previous = new Map(
        baseline.t.map((time, index) => [time, baseline.series.nozzle?.n[index] ?? 0]),
      );
      await page.waitForResponse(async (response) => {
        const url = new URL(response.url());
        const since = url.searchParams.get("since");
        if (!jobSeries(url) || !since) return false;
        expect(response.ok()).toBe(true);
        expect(url.searchParams.get("since_step")).toBe("5s");
        const delta: TelemetrySeries = await response.json();
        expect(delta.job).toMatchObject({ id: print.id, finished_at: null });
        return delta.t.some(
          (time, index) =>
            Date.parse(time) > Date.parse(since) &&
            (delta.series.nozzle?.n[index] ?? 0) > (previous.get(time) ?? 0),
        );
      });
      await expect(thisPrint).toBeChecked();
      await expect(page).toHaveURL((url) => url.searchParams.get("job") === String(print.id));
      await expect(telemetry.getByRole("figure", { name: "Printer state" })).toContainText(
        /printing/i,
      );

      await expect(async () => {
        const params = new URLSearchParams({
          printer_id: String(printerId),
          job_id: String(print.id),
          series: "nozzle",
        });
        const response = await page.request.get(`/api/v1/analytics/series?${params}`);
        expect(response.ok()).toBe(true);
        const history: {
          job?: { finished_at: string | null; summary: { samples: number } | null };
        } = await response.json();
        expect(history.job?.finished_at).toBeTruthy();
        expect(history.job?.summary?.samples).toBeGreaterThan(0);
      }).toPass({ timeout: 55_000 });
      await page.goto(`${path}?tab=jobs`);
      await page.getByRole("link", { name: "View telemetry", exact: true }).click();
      await expect(telemetry.getByText("Hotend peak (°C)")).toBeVisible();

      await page.goto("/statistics?tab=series");
      await expect(page.getByRole("heading", { name: "Print outcomes" })).toBeVisible();
      await page.goto("/printers");
      await page.getByRole("tab", { name: "Fleet analytics", exact: true }).click();
      await expect(page.getByRole("table", { name: "Printer utilization" })).toContainText(name);
    } finally {
      expect((await page.request.delete(`/api/v1${path}`)).ok()).toBe(true);
    }
  });
});
