/**
 * A person watching a Bambu printer reads what it does, what is wrong and why it
 * does not connect, without knowing its codes. Every address and serial is made up.
 */
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import type { PrinterSnapshot } from "@/types";
import { useMockApi } from "./_setup";

useMockApi();
test.use({ viewport: { width: 1920, height: 1080 } });

const LONG_NAME =
  "Workshop back wall, second shelf, printer for technical parts in glass-filled nylon";
const SERIAL = "00M00A000000000";
const HEALTH_CODE = "0300_0100_0001_0007";

async function showBambu(page: Page, over: Record<string, string | null>) {
  await page.route("**/api/v1/printers/3", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({
      response,
      json: {
        ...data,
        provider: "bambu_lan",
        model_name: "Bambu Lab P1S",
        bambu_host: "192.0.2.10",
        bambu_serial: SERIAL,
        has_bambu_access_code: true,
        capabilities: { ...data.capabilities, can_list_files: false, can_send_gcode: false },
        ...over,
      },
    });
  });
}

async function openPrinter(page: Page, name: string, tab = "status") {
  await page.goto(`/printers/3?tab=${tab}`);
  await expect(page.getByRole("heading", { level: 1, name })).toBeVisible({ timeout: 45_000 });
  const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
  if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
  await expect(sidebar).toHaveAttribute("aria-expanded", "false");
}

async function keepCapture(page: Page, info: TestInfo, name: string) {
  await page.screenshot({ path: info.outputPath(`${name}.png`), animations: "disabled" });
}

async function sendSnapshot(page: Page, data: PrinterSnapshot) {
  await page.routeWebSocket(/\/api\/v1\/printers\/3\/ws\?/, (socket) => {
    socket.send(JSON.stringify({ type: "snapshot", data }));
  });
}

function amsUnit(unit: number) {
  return {
    unit: String(unit),
    name: "ABCD"[unit],
    model: unit === 1 ? "ams_2_pro" : "ams",
    humidity_percent: unit === 1 ? 18 : null,
    dryness: unit === 1 ? 5 : 4 - unit,
    temperature: 26.4 + unit,
    drying_minutes: unit === 1 ? 245 : 0,
  };
}

test.describe("Printer condition", () => {
  test("reads a print with a fault from the printer page", async ({ page }, info) => {
    await showBambu(page, { name: LONG_NAME, status: "printing" });
    await page.route("**/api/v1/printers/3/material-state", (route) =>
      route.fulfill({
        json: {
          printer_id: 3,
          updated_at: "2026-01-01T00:00:00Z",
          provider_sync_enabled: true,
          tools: [],
          slots: Array.from({ length: 16 }, (_, index) => ({
            slot_key: `ams:${Math.floor(index / 4)}:${index % 4}`,
            label: `${"ABCD"[Math.floor(index / 4)]}${(index % 4) + 1}`,
            source: "bambu_ams",
            confidence: "provider_reported",
            state: "loaded",
            material_type: index % 5 ? "PETG" : "PPA-CF",
            color_hex: "#4169E1",
            stale: false,
          })),
        },
      }),
    );
    await page.routeWebSocket(/\/api\/v1\/printers\/3\/ws\?/, (socket) => {
      socket.send(
        JSON.stringify({
          type: "snapshot",
          data: {
            print_stats: {
              state: "printing",
              filename: `${"gearbox-housing-revision-14-".repeat(4)}plate-1.gcode.3mf`,
              remaining_minutes: 95,
              external_current_layer: 12,
              external_total_layers: 310,
              stage: "filament_change",
            },
            virtual_sdcard: { progress: 0.04 },
            extruder: { temperature: 219.6, target: 220 },
            heater_bed: { temperature: 59.8, target: 60 },
            faults: {
              active: [
                { code: "0700_8011", severity: null, part: "ams", cause: "filament_runout" },
                {
                  code: HEALTH_CODE,
                  severity: "serious",
                  part: "motion",
                  cause: "bed_temperature_sensor",
                },
                { code: "0C00_0100_0001_0001", severity: "notice", part: "camera", cause: null },
              ],
              maintenance: [],
            },
            material_units: { units: [0, 1, 2, 3].map(amsUnit) },
            device: { firmware: "01.08.02.00", wifi_dbm: -67, developer_mode: "off" },
          },
        }),
      );
    });
    await openPrinter(page, LONG_NAME);

    const job = page.getByRole("region", { name: "Current job" });
    await expect(job.getByText("Changing filament")).toBeVisible();
    await expect(job.getByText("Finishes")).toBeVisible();
    await expect(job.getByText("The filament ran out. Load another spool.")).toBeVisible();
    await expect(job.getByRole("link", { name: new RegExp(HEALTH_CODE) })).toHaveAttribute(
      "href",
      new RegExp(`${HEALTH_CODE}$`),
    );
    const last = page.getByRole("region", { name: "AMS D" });
    await expect(last.getByRole("listitem").last()).toContainText("D4");
    await expect(page.getByRole("region", { name: "AMS B" })).toContainText(
      "Humidity 18% · 27 °C · Drying, 4h 5m left",
    );
    const facts = page.getByRole("region", { name: "This printer" });
    await expect(facts).toContainText("01.08.02.00");
    await expect(facts).toContainText("Off: PrintStash can only watch");
    await keepCapture(page, info, "printing-with-faults");
    await facts.scrollIntoViewIfNeeded();
    await keepCapture(page, info, "four-ams-units");
  });

  test("reads both nozzles of a printer that has two", async ({ page }, info) => {
    await showBambu(page, { name: "Two nozzles", status: "printing", model_name: "Bambu Lab H2D" });
    await sendSnapshot(page, {
      print_stats: { state: "printing", filename: "bracket.gcode.3mf" },
      extruder: { temperature: 218, target: 220 },
      heater_bed: { temperature: 60, target: 60 },
      "temperature_sensor nozzle T0": { side: "right", temperature: null, target: null },
      "temperature_sensor nozzle T1": { side: "left", temperature: 218, target: 220 },
      toolhead: { extruder: "extruder1" },
    });
    await openPrinter(page, "Two nozzles");

    const nozzles = page.getByRole("region", { name: "Temperatures" }).getByRole("list", {
      name: "Nozzles",
    });
    await expect(nozzles.getByRole("listitem")).toHaveText([
      "Left nozzleActive218 °CTarget 220 °C",
      "Right nozzleUnavailable",
    ]);
    await keepCapture(page, info, "two-nozzles");
  });

  test("reads the upkeep a printer asks for apart from its faults", async ({ page }, info) => {
    await showBambu(page, { name: "Needs care", status: "ready" });
    await sendSnapshot(page, {
      print_stats: { state: "standby" },
      faults: {
        active: [{ code: HEALTH_CODE, severity: "serious", part: "motion", cause: null }],
        maintenance: [
          { code: "0501_0400_0003_0002", task: "lubricate_lead_screws" },
          { code: "2900_0000_0003_0001", task: "replace_air_filter" },
        ],
      },
    });
    await openPrinter(page, "Needs care");

    const upkeep = page.getByRole("region", { name: "Maintenance", exact: true });
    await expect(upkeep.getByRole("listitem")).toHaveCount(2);
    await expect(upkeep).toContainText("Lubricate the lead screws.");
    const faults = page.getByRole("list", { name: "Reported by the printer" });
    await expect(faults.getByRole("listitem")).toHaveCount(1);
    await expect(faults).toContainText("The motion system reports a problem.");
    await keepCapture(page, info, "maintenance-beside-a-fault");
  });

  test("finds out why a printer never connected", async ({ page }, info) => {
    await showBambu(page, {
      name: "New printer",
      status: "offline",
      last_seen_at: null,
      last_error: null,
    });
    await page.route("**/api/v1/printers/3/diagnostics", (route) =>
      route.fulfill({
        json: {
          printer_id: 3,
          provider: "bambu_lan",
          ok: false,
          checks: [
            { name: "configuration", ok: true },
            { name: "address", ok: true },
            { name: "reachable", ok: true },
            { name: "provider_info", ok: false, code: "provider_authentication_failed" },
            { name: "live_status", ok: false, code: "printer_offline" },
            { name: "file_transfer", ok: false, code: "printer_file_port_closed" },
          ],
          capabilities: { can_start: true, can_upload: true, can_live_status: true },
          notes: [],
          unsupported_actions: [],
        },
      }),
    );
    await page.route("**/api/v1/printers/3/diagnostic-report", (route) =>
      route.fulfill({
        json: {
          format: "printstash-printer-report-1",
          provider: "bambu_lan",
          model: "Bambu Lab P1S",
          checks: [{ name: "provider_info", ok: false, problem: "provider_authentication_failed" }],
        },
      }),
    );
    await page.route("**/api/v1/printers/3/messages", (route) =>
      route.fulfill({
        json: {
          heard_here: true,
          messages: [
            {
              at: "2026-01-01T10:00:00Z",
              kind: "message",
              content: { print: { command: "push_status", gcode_state: "IDLE", wifi_signal: -67 } },
              withheld: 9,
              problem: null,
            },
            {
              at: "2026-01-01T10:00:05Z",
              kind: "problem",
              content: null,
              withheld: 0,
              problem: "provider_authentication_failed",
            },
          ],
        },
      }),
    );
    await openPrinter(page, "New printer");
    await expect(page.getByText("PrintStash has never reached this printer.")).toBeVisible();
    await keepCapture(page, info, "never-connected");

    await page.getByRole("button", { name: "Why does it not connect?" }).click();
    await expect(page.getByRole("row", { name: /Printer information/ })).toContainText(
      "The printer refused the access code.",
    );
    await page.getByRole("button", { name: "Show messages" }).click();
    await expect(page.getByText("Values left out: 9")).toBeVisible();
    await page.getByRole("button", { name: "Create report" }).click();
    await expect(page.getByRole("button", { name: "Copy report" })).toBeVisible();
    await keepCapture(page, info, "why-it-does-not-connect");
  });

  test("tells which printer frees up first", async ({ page }, info) => {
    const rows = [
      { name: "New printer", remaining: 310 },
      { name: LONG_NAME, remaining: 42 },
    ].map(({ name, remaining }, index) => ({
      printer_id: 3 + index,
      name,
      group: null,
      status: "printing",
      progress: 0.4,
      remaining_minutes: remaining,
      loaded_slots: [],
      nozzle_diameter_mm: 0.4,
      current_job_id: index + 1,
      current_job_name: "gearbox-housing-revision-14",
      current_priority: "normal",
      next_job_id: null,
      next_job_name: null,
      next_priority: null,
      drain_mode: false,
      maintenance: false,
      pending_operator_release: false,
    }));
    await page.route(/\/api\/v1\/printers(\?.*)?$/, async (route) => {
      const response = await route.fetch();
      const [printer] = await response.json();
      await route.fulfill({
        response,
        json: rows.map((row) => ({
          ...printer,
          id: row.printer_id,
          name: row.name,
          status: "printing",
        })),
      });
    });
    await page.route("**/api/v1/fleet/summary", (route) =>
      route.fulfill({
        json: {
          total_printers: 2,
          queued_jobs: 0,
          active_jobs: 2,
          draining_printers: 0,
          maintenance_printers: 0,
          attention_jobs: 0,
          printers: rows,
        },
      }),
    );
    await page.goto("/printers");
    await expect(page.getByText(`Next printer free: ${LONG_NAME}`)).toBeVisible({
      timeout: 45_000,
    });
    await expect(page.getByRole("article").getByText("Finishes")).toHaveCount(2);
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await keepCapture(page, info, "fleet-next-free");
  });
});
