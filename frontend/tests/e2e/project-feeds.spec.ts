/** The browser persists plate-local feed choices and gives a held job an edit path. */

import { expect, test } from "@playwright/test";
import { aPrinter } from "../../src/test-support/factories";
import { collapseNavigationSidebar } from "../e2e-real/util";
import { useMockApi } from "./_setup";
import type { FeedAssignment, FeedSelection } from "@/types/printers";

useMockApi();

test.describe("project feed assignment", () => {
  test("corrects a held feed assignment from the queue", async ({ page }, testInfo) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const printer = aPrinter({ id: 77, name: "Workshop P1S", provider: "bambu_lan" });
    let revisionId = 0;
    let changed = false;
    let saved: FeedAssignment[] = [];
    await page.route("**/api/v1/printers", (route) => route.fulfill({ json: [printer] }));
    await page.route("**/api/v1/models/1", async (route) => {
      const response = await route.fetch();
      const model = await response.json();
      const revision = model.files.find(
        (file: { file_type: string }) => file.file_type === "gcode",
      );
      revisionId = revision.id;
      revision.original_filename = "project.gcode.3mf";
      await route.fulfill({ response, json: model });
    });
    await page.route("**/api/v1/files/*/gcode-plates", (route) =>
      route.fulfill({
        json: {
          plates: [1, 2],
          identities: [],
          plate_metadata: [],
          filaments_by_plate: {
            1: [{ tool_index: 1, material_type: "PETG", color_hex: "#000000", used_g: 10 }],
            2: [
              { tool_index: 0, material_type: "PLA", color_hex: "#445566", used_g: 2.5 },
              { tool_index: 2, material_type: "PLA", color_hex: "#112233", used_g: 4.25 },
            ],
          },
        },
      }),
    );
    await page.route("**/api/v1/printers/77/material-state", (route) =>
      route.fulfill({
        json: {
          printer_id: 77,
          provider_sync_enabled: true,
          tools: [],
          slots: [
            {
              slot_key: "ams:0:0",
              label: "AMS 1 tray 1",
              color_hex: changed ? "#FF6633" : "#445566",
              tray_uuid: "A1",
            },
            { slot_key: "ams:0:1", label: "AMS 1 tray 2", color_hex: "#112233", tray_uuid: "B1" },
          ].map((slot) => ({
            ...slot,
            source: "bambu_ams",
            state: "loaded",
            material_type: "PLA",
            stale: false,
          })),
        },
      }),
    );
    await page.route("**/api/v1/fleet/compatibility", (route) =>
      route.fulfill({
        json: {
          file_id: revisionId,
          sliced_for: null,
          requirements: [],
          nozzle_diameter_mm: null,
          printers: [
            {
              printer_id: 77,
              verdict: "compatible",
              reasons: [],
              missing_materials: [],
              color_advisories: [],
              compatibility_confirmation: null,
            },
          ],
        },
      }),
    );
    const job = () => ({
      id: 901,
      file_id: revisionId,
      model_id: 1,
      printer_id: 77,
      plate_index: 2,
      display_name: "project.gcode.3mf",
      remote_filename: "project.gcode.3mf",
      state: "queued",
      source: "vault",
      routing_strategy: "manual",
      queue_position: 1,
      priority: "normal",
      progress: 0,
      created_at: "2026-12-10T00:00:00Z",
      updated_at: "2026-12-10T00:01:00Z",
      hold_reason: changed && saved[0]?.expected_color !== "#FF6633" ? "feed_color_changed" : null,
      feed_assignment: saved,
    });
    await page.route("**/api/v1/fleet/queue**", async (route) => {
      const method = route.request().method();
      if (method === "POST" || method === "PATCH") {
        const payload: { feed_assignment: FeedSelection[] } = route.request().postDataJSON();
        saved = payload.feed_assignment.map((item) => ({ ...item, spool_replaced: false }));
        await route.fulfill({ status: method === "POST" ? 201 : 200, json: job() });
        return;
      }
      await route.fulfill({ json: saved.length ? [job()] : [] });
    });

    await page.goto("/");
    await collapseNavigationSidebar(page);
    const card = page.getByRole("article").filter({
      has: page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true }),
    });
    await card.hover();
    await card.getByRole("button", { name: "Print Rev 1", exact: true }).click();
    const send = page.getByRole("dialog", { name: /^Send Rev/ });
    await send.getByRole("radio", { name: /^Plate 02/ }).check();
    await send.getByRole("radio", { name: "Add to queue", exact: true }).check();
    const prepare = page.getByRole("dialog", { name: "Add to queue", exact: true });
    await prepare.getByRole("button", { name: "Printer", exact: true }).click();
    await page.getByText("Workshop P1S", { exact: true }).last().click();
    await expect(
      prepare
        .getByRole("group", { name: /^Filament 1/ })
        .getByRole("radio", { name: /AMS 1 tray 1/ }),
    ).toBeChecked();
    await expect(
      prepare
        .getByRole("group", { name: /^Filament 3/ })
        .getByRole("radio", { name: /AMS 1 tray 2/ }),
    ).toBeChecked();
    await expect(prepare.getByText("2.5 g estimated")).toBeVisible();
    expect(await prepare.getByRole("group", { name: /^Filament 2/ }).count()).toBe(0);
    await page.screenshot({ path: testInfo.outputPath("prepare-feeds.png") });
    await prepare.getByRole("button", { name: "Add to queue", exact: true }).click();
    await expect(prepare).toBeHidden();
    expect(saved.map((row) => row.filament_index)).toEqual([0, 2]);

    changed = true;
    await page.goto("/printers?tab=queue");
    const register = page.locator(".queue-register");
    await expect(register.getByText("An assigned feed has a different color.")).toBeVisible();
    await page.locator(".queue-register-actions").getByRole("button", { name: /edit/i }).click();
    const edit = page.getByRole("dialog", { name: "Edit queue job" });
    const first = edit.getByRole("group", { name: /^Filament 1/ });
    await expect(
      first.getByText("AMS 1 tray 1 no longer holds the filament you chose. Choose a feed again."),
    ).toBeVisible();
    await expect(edit.getByRole("button", { name: "Save job" })).toBeDisabled();
    await page.screenshot({ path: testInfo.outputPath("held-feeds.png") });
    await first.getByRole("radio", { name: /AMS 1 tray 1/ }).check();
    await edit.getByRole("button", { name: "Save job" }).click();
    await expect(edit).toBeHidden();
    await page.reload();
    await expect(register.getByText("project.gcode.3mf", { exact: true })).toBeVisible();
    await expect(register.getByText("An assigned feed has a different color.")).toHaveCount(0);
    expect(saved[0]?.expected_color).toBe("#FF6633");
  });
});
