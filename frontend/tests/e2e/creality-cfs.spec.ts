/** A Moonraker printer with a Creality CFS shows what each slot holds. */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();

const SLOTS = [
  { position: "A", state: "loaded", material: "PLA", color: "#000000" },
  { position: "B", state: "loaded", material: "PLA", color: "#FFFFFF" },
  { position: "C", state: "loaded", material: "PETG", color: "#9EA7AE" },
  { position: "D", state: "unknown", material: null, color: null },
] as const;

test.describe("Creality CFS feeds", () => {
  test("shows the material in each CFS slot", async ({ page }, testInfo) => {
    await page.route("**/api/v1/printers/3/material-state", (route) =>
      route.fulfill({
        json: {
          printer_id: 3,
          updated_at: "2026-01-01T00:00:00Z",
          provider_sync_enabled: true,
          tools: [],
          slots: SLOTS.map(({ position, state, material, color }) => ({
            slot_key: `creality_cfs:1:${position}`,
            label: `CFS 1 slot ${position}`,
            tool_key: null,
            source: "creality_cfs",
            confidence: "provider_reported",
            state,
            material_type: material,
            material_brand: null,
            color_hex: color,
            spool_id: null,
            spool_name: null,
            spool_filament_id: null,
            external_spool_id: null,
            observed_at: "2026-01-01T00:00:00",
            stale: false,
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

    const unit = page.getByRole("region", { name: "CFS 1" });
    const slots = unit.getByRole("listitem");
    await expect(slots).toHaveText([
      /Slot A\s*PLA/,
      /Slot B\s*PLA/,
      /Slot C\s*PETG/,
      /Slot D\s*unknown/,
    ]);
    await expect(slots.nth(2).getByTitle("#9EA7AE")).toBeVisible();
    await expect(unit.getByRole("button", { name: "Edit" })).toHaveCount(0);
    await unit.screenshot({ path: testInfo.outputPath("creality-cfs-slots.png") });
  });
});
