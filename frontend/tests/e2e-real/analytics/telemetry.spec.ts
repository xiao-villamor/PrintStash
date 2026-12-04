/** A printer's real sampled readings remain available through shareable telemetry ranges. */
import { test, expect } from "../helpers";
import { collapseNavigationSidebar } from "../util";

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
      const range = telemetry.getByRole("combobox", { name: "Range", exact: true });
      await expect(range).toHaveValue("15m");
      await range.selectOption("1h");
      await expect(page).toHaveURL(/range=1h/);
      await page.reload();
      await expect(range).toHaveValue("1h");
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
    } finally {
      expect((await page.request.delete(`/api/v1${path}`)).ok()).toBe(true);
    }
  });
});
