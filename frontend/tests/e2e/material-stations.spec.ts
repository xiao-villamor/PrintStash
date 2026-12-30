/** The Materials tab shows what a printer's material station reports. */
import { expect, test, type Page } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();

type Slot = {
  key: string;
  state?: "loaded" | "empty" | "unknown";
  basis?: "sensor" | "tag" | "declared" | "unknown";
  material?: string;
  brand?: string;
  color?: string;
  spool?: number;
  stale?: boolean;
};

async function openMaterials(page: Page, source: string, slots: Slot[]) {
  await page.route("**/api/v1/printers/3/material-state", (route) =>
    route.fulfill({
      json: {
        printer_id: 3,
        updated_at: "2026-01-01T00:00:00Z",
        provider_sync_enabled: true,
        tools: [],
        slots: slots.map((slot) => ({
          slot_key: `${source}:${slot.key}`,
          label: slot.key,
          tool_key: null,
          source,
          confidence: "provider_reported",
          state: slot.state ?? "loaded",
          presence_basis: slot.basis ?? "sensor",
          material_type: slot.material ?? null,
          material_brand: slot.brand ?? null,
          color_hex: slot.color ?? null,
          spool_id: null,
          spool_name: null,
          spool_filament_id: null,
          external_spool_id: slot.spool ?? null,
          observed_at: "2026-01-01T00:00:00",
          stale: slot.stale ?? false,
        })),
      },
    }),
  );
  await page.route("**/api/v1/fleet/printers/3/maintenance-*", (route) =>
    route.fulfill({ json: [] }),
  );

  await page.goto("/printers/3?tab=materials");
  const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
  await expect(sidebar).toBeVisible({ timeout: 45_000 });
  if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
  await expect(sidebar).toHaveAttribute("aria-expanded", "false");
}

test.describe("Material stations", () => {
  test("shows a QIDI Box beside its external spool", async ({ page }) => {
    await openMaterials(page, "qidi_box", [
      { key: "0:1", material: "PLA", brand: "QIDI", color: "#1F6FEB", spool: 12 },
      { key: "0:2", state: "empty" },
      { key: "external", state: "unknown", basis: "declared", material: "TPU" },
    ]);

    await expect(page.getByRole("region", { name: "QIDI Box 1" }).getByRole("listitem")).toHaveText(
      [/Slot 1\s*PLA\s*QIDI\s*FilaMan #12/, /Slot 2\s*empty/],
    );
    await expect(page.getByText("External spool", { exact: true })).toBeVisible();
    await expect(page.getByText("unknown · TPU")).toBeVisible();
  });

  test("shows each gate of a multi-material unit", async ({ page }) => {
    await openMaterials(page, "happy_hare", [
      { key: "0:0", basis: "unknown", material: "PLA", brand: "Sample Maker", spool: 31 },
      { key: "0:1", basis: "unknown", state: "empty" },
      { key: "0:2", basis: "unknown", state: "unknown", material: "ABS" },
    ]);

    await expect(
      page.getByRole("region", { name: "Multi-material unit" }).getByRole("listitem"),
    ).toHaveText([
      /Gate 0\s*PLA\s*Sample Maker\s*Spoolman #31/,
      /Gate 1\s*empty/,
      /Gate 2\s*unknown · ABS/,
    ]);
  });

  test("shows each toolhead of a Snapmaker U1", async ({ page }) => {
    await openMaterials(page, "snapmaker_u1", [
      { key: "0:1", material: "PLA", brand: "Snapmaker", color: "#1F6FEB" },
      { key: "0:2", basis: "declared", material: "PETG" },
      { key: "0:3", material: "ABS", stale: true },
    ]);

    await expect(page.getByRole("region", { name: "Toolheads" }).getByRole("listitem")).toHaveText([
      /Toolhead 1\s*PLA\s*Snapmaker/,
      /Toolhead 2\s*PETG\s*No sensor reading/,
      /Toolhead 3\s*ABS · Stale/,
    ]);
  });

  test("shows written lanes without claiming a spool", async ({ page }) => {
    await openMaterials(page, "moonraker_lanes", [
      { key: "0:0", basis: "unknown", state: "unknown", material: "PLA", spool: 31 },
      { key: "0:1", basis: "unknown", state: "unknown" },
    ]);

    await expect(
      page.getByRole("region", { name: "Filament lanes" }).getByRole("listitem"),
    ).toHaveText([/Lane 0\s*unknown · PLA\s*Spoolman #31/, /Lane 1\s*unknown$/]);
  });

  test("shows each slot of a Flashforge station", async ({ page }) => {
    await openMaterials(page, "flashforge_station", [
      { key: "0:1", basis: "unknown", material: "PLA", color: "#1F6FEB" },
      { key: "0:2", basis: "unknown", state: "empty" },
      { key: "0:3", basis: "unknown" },
      { key: "0:4", basis: "unknown", state: "unknown" },
    ]);

    await expect(
      page.getByRole("region", { name: "Material station" }).getByRole("listitem"),
    ).toHaveText([/Slot 1\s*PLA/, /Slot 2\s*empty/, /Slot 3\s*Loaded/, /Slot 4\s*unknown/]);
  });

  test("shows a CFS beside its external spool", async ({ page }) => {
    await openMaterials(page, "creality_cfs", [
      { key: "1:A", basis: "tag", material: "PLA", brand: "Creality", color: "#1F6FEB" },
      { key: "1:B", basis: "unknown", state: "empty" },
      { key: "1:C", basis: "unknown" },
      { key: "external", state: "unknown", basis: "declared", material: "TPU" },
    ]);

    await expect(page.getByRole("region", { name: "CFS 1" }).getByRole("listitem")).toHaveText([
      /Slot A\s*PLA\s*Creality/,
      /Slot B\s*empty/,
      /Slot C\s*Loaded/,
    ]);
    await expect(page.getByText("External spool", { exact: true })).toBeVisible();
    await expect(page.getByText("unknown · TPU")).toBeVisible();
  });

  test("shows each slot of a Canvas", async ({ page }) => {
    await openMaterials(page, "elegoo_canvas", [
      { key: "0:1", basis: "unknown", material: "PLA", brand: "ELEGOO", color: "#1F6FEB" },
      { key: "0:2", basis: "unknown", state: "empty" },
      { key: "0:3", basis: "unknown", state: "unknown", material: "PETG", stale: true },
    ]);

    await expect(page.getByRole("region", { name: "Canvas 1" }).getByRole("listitem")).toHaveText([
      /Slot 1\s*PLA\s*ELEGOO/,
      /Slot 2\s*empty/,
      /Slot 3\s*unknown · PETG · Stale/,
    ]);
  });

  test("fits a station with 64 long-named slots", async ({ page }) => {
    await openMaterials(
      page,
      "happy_hare",
      Array.from({ length: 64 }, (_, gate) => ({
        key: `0:${gate}`,
        basis: "unknown" as const,
        material: "PETG-CF-HighTemperatureEngineering",
        brand: "A Filament Maker With A Remarkably Long Name",
      })),
    );

    const unit = page.getByRole("region", { name: "Multi-material unit" });
    await expect(unit.getByRole("listitem")).toHaveCount(64);
    const overflow = await unit.evaluate((node) => node.scrollWidth - node.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
