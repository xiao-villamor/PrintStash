/** Follow the printer's selected tool and fitted chamber sensors over a real subscription. */
import { expect, test } from "../installations/fixtures";
import { openWorkshop } from "./workshop";

test.describe("Live nozzle and chamber temperatures", () => {
  test("tracks the selected U1 nozzle through a tool change", async ({ site }, info) => {
    const { installation, page, printer } = await openWorkshop(
      site,
      ["--controls", "--profile=snapmaker_u1"],
      { provider_variant: "snapmaker_u1" },
    );
    expect(printer.provider_variant).toBe("snapmaker_u1");
    await page.goto(`/printers/${printer.id}`);
    const heaters = page.getByRole("figure", { name: "Heater history" });
    const machine = page.getByRole("region", { name: "Machine" });
    await expect(heaters.getByText("220 °C", { exact: true }).first()).toBeVisible();
    await expect(machine.getByText("34 °C", { exact: true })).toBeVisible();

    const changed = await page.request.post(`${installation.emulator}/emulator/tool?index=3`);
    expect(changed.ok()).toBe(true);
    await expect(heaters.getByText("205 °C", { exact: true }).first()).toBeVisible();
    await page.reload();
    await expect(heaters.getByText("205 °C", { exact: true }).first()).toBeVisible();
    await expect(machine.getByText("34 °C", { exact: true })).toBeVisible();
    await page.screenshot({ path: info.outputPath("u1.png") });
  });

  test("uses the chamber heater when the sensor disappears", async ({ site }) => {
    const { installation, page, printer } = await openWorkshop(site, ["--controls"]);
    const chamber = `${installation.emulator}/emulator/chamber`;
    const machine = page.getByRole("region", { name: "Machine" });
    async function report(source: string, temperature?: number) {
      const params = new URLSearchParams({ source });
      if (temperature !== undefined) params.set("temperature", String(temperature));
      expect((await page.request.post(chamber, { params })).ok()).toBe(true);
    }
    await page.goto(`/printers/${printer.id}`);
    await report("heater_generic chamber", 35);
    await expect(machine.getByText("35 °C", { exact: true })).toBeVisible();
    await report("temperature_sensor chamber", 0);
    await expect(machine.getByText("0 °C", { exact: true })).toBeVisible();
    await report("temperature_sensor chamber");
    await expect(machine.getByText("35 °C", { exact: true })).toBeVisible();
  });
});
