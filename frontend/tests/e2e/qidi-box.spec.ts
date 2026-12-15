/** A Moonraker printer with a QIDI Box shows each Box slot it reports. */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();

const OCCUPANCY = [
  { state: "loaded", number: 7 },
  { state: "empty", number: null },
  { state: "loaded", number: null },
  { state: "unknown", number: null },
] as const;

test.describe("QIDI Box feeds", () => {
  test("shows each Box slot with FilaMan's spool number", async ({ page }, testInfo) => {
    await page.route("**/api/v1/printers/3/material-state", (route) =>
      route.fulfill({
        json: {
          printer_id: 3,
          updated_at: "2026-01-01T00:00:00Z",
          provider_sync_enabled: true,
          tools: [],
          slots: OCCUPANCY.map(({ state, number }, index) => ({
            slot_key: `qidi_box:0:${index + 1}`,
            label: `Box 1 slot ${index + 1}`,
            tool_key: null,
            source: "qidi_box",
            confidence: "provider_reported",
            state,
            material_type: null,
            material_brand: null,
            color_hex: null,
            spool_id: null,
            spool_name: null,
            spool_filament_id: null,
            external_spool_id: number,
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

    const box = page.getByRole("region", { name: "QIDI Box 1" });
    const slots = box.getByRole("listitem");
    await expect(slots).toHaveCount(4);
    await expect(slots.nth(0)).toContainText("Slot 1");
    await expect(slots.nth(0)).toContainText("FilaMan #7 (unverified)");
    await expect(slots.nth(1)).toContainText("empty");
    await expect(slots.nth(3)).toContainText("unknown");
    // A reported slot belongs to the printer; only manual feeds are editable.
    await expect(box.getByRole("button", { name: "Edit" })).toHaveCount(0);
    await box.screenshot({ path: testInfo.outputPath("qidi-box-slots.png") });
  });
});
