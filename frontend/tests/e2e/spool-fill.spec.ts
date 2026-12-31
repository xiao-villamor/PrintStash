/**
 * Operators see how much filament each spool holds, which spool each printer
 * runs, and which outlet powers it, and can assign that outlet from the card.
 */
import { expect, test } from "@playwright/test";
import { useMockApi } from "./_setup";

useMockApi();

const spool = {
  selection_target: null,
  filament_id: 1,
  name: null,
  vendor_name: "Prusament",
  material: "PLA",
  color_hex: "#1E1E24",
  cost_per_kg: 29.99,
  archived: false,
  location: "Dry box A",
};

test.describe("spool fill, active spools and outlets", () => {
  test("Materials gauges the filament left on each spool", async ({ page }) => {
    await page.route("**/api/v1/spoolman/spools*", (route) =>
      route.fulfill({
        json: [
          {
            ...spool,
            id: 1,
            filament_name: "Galaxy Black",
            remaining_weight: 812,
            used_weight: 188,
          },
          {
            ...spool,
            id: 5,
            filament_name: "Cotton White",
            remaining_weight: 120,
            used_weight: 880,
          },
        ],
      }),
    );
    await page.route("**/api/v1/spoolman", (route) =>
      route.fulfill({
        json: {
          edit_epoch: "a".repeat(32),
          edit_version: 1,
          enabled: true,
          base_url: "http://spoolman.test:7912",
          has_api_key: false,
          write_enabled: true,
          write_force: false,
          connected: true,
          version: "0.22.1",
          error: null,
          http_status: null,
          native_hook_detected: false,
        },
      }),
    );

    await page.goto("/materials");
    const full = page.getByRole("row", { name: /Galaxy Black/ });
    await expect(full.getByRole("meter", { name: "Filament left" })).toHaveAttribute(
      "aria-valuenow",
      "81",
    );
    await expect(full.getByText("81%")).toBeVisible();
    const low = page.getByRole("row", { name: /Cotton White/ });
    await expect(low.getByRole("meter")).toHaveAttribute("aria-valuenow", "12");
  });

  test("printer cards show loaded spools beside the bound outlet", async ({ page }) => {
    await page.route("**/api/v1/fleet/summary", (route) =>
      route.fulfill({
        json: {
          total_printers: 1,
          queued_jobs: 0,
          active_jobs: 0,
          draining_printers: 0,
          maintenance_printers: 0,
          attention_jobs: 0,
          printers: [
            {
              printer_id: 3,
              name: "Voron",
              status: "ready",
              progress: null,
              group: null,
              loaded_slots: ["Tool 0 · PLA · #1E1E24"],
              loaded_material_slots: [
                {
                  slot_key: "tool0",
                  label: "Tool 0",
                  material_type: "PLA",
                  material_brand: "Prusament",
                  spool_filament_id: 1,
                  color_hex: "#1E1E24",
                  spool_id: 1,
                  spool_name: "Galaxy Black",
                  remain_percent: null,
                },
              ],
              nozzle_diameter_mm: 0.4,
              power: {
                connection_name: "Voron plug",
                health: "connected",
                watts: 163.5,
                observed_at: "2026-12-14T10:00:00",
              },
              current_job_id: null,
              current_job_name: null,
              current_priority: null,
              next_job_id: null,
              next_job_name: null,
              next_priority: null,
              drain_mode: false,
              maintenance: false,
              pending_operator_release: false,
              failure_suspected: false,
            },
          ],
        },
      }),
    );
    await page.route("**/api/v1/fleet/spool-levels", (route) =>
      route.fulfill({
        json: {
          status: "available",
          read_at: "2026-12-14T10:00:00",
          levels: [
            {
              printer_id: 3,
              slot_key: "tool0",
              spool_id: 1,
              remaining_weight: 812,
              used_weight: 188,
            },
          ],
        },
      }),
    );
    await page.goto("/printers");
    const tile = page
      .getByRole("region", { name: "Filaments" })
      .getByRole("button", { name: /#1 · Galaxy Black/ });
    await expect(tile.getByRole("meter")).toHaveAttribute("aria-valuenow", "81");
    await expect(page.getByRole("region", { name: "Power" })).toContainText("Voron plug164 W");
    await tile.click();
    await expect(
      page.getByRole("dialog", { name: "Feed Tool 0" }).getByRole("link", { name: "Change spool" }),
    ).toHaveAttribute("href", "/printers/3?tab=materials");
  });

  test("connection settings from a card manage the printer's outlet", async ({ page }) => {
    await page.route("**/api/v1/printers/3/energy-binding", (route) =>
      route.fulfill({
        json: {
          id: 7,
          connection_id: 4,
          physical_id: "shelly-voron",
          energy_entity: null,
          power_entity: "switch:0",
          cadence_s: 30,
          publication_s: 30,
          max_power_w: 3600,
          derived: true,
          started_at: "2026-12-01T10:00:00Z",
          health: "connected",
          last_success: null,
          error_code: null,
        },
      }),
    );
    await page.route("**/api/v1/energy/connections?*", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              id: 4,
              name: "Voron plug",
              version: 1,
              provider: "shelly",
              allow_http: true,
              last_success: null,
              health: "connected",
              error_code: null,
            },
          ],
          next_cursor: null,
        },
      }),
    );
    await page.goto("/printers");
    await page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "ender", exact: true }) })
      .click({ button: "right" });
    await page.getByRole("menuitem", { name: "Edit connection", exact: true }).click();

    const power = page
      .getByRole("dialog", { name: "Edit printer connection" })
      .getByRole("region", { name: "Power" });
    const outlet = power.getByRole("combobox", { name: "Outlet" });
    await expect(outlet).toHaveValue("4");
    await expect(outlet.locator("option:checked")).toHaveText(/^Voron plug · Shelly/);
    await expect(power).toContainText("Estimated energy source");
  });
});
