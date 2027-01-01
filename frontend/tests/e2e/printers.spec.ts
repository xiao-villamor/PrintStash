/*
 * The printer list and one printer's detail page, through the frontend proxy.
 *
 * Both go through the proxy rather than straight at the API, and that is what is
 * under test: a proxy path that stops resolving gives an empty fleet with no
 * error, which reads as "no printers configured" to a user who has several.
 *
 * The detail route is parametrized, so the dynamic id has to survive the render.
 * An id that arrives as `NaN` produces a page that loads, looks right, and shows
 * live status for nothing.
 */
import { expect, test, type Locator, type Page, type WebSocketRoute } from "@playwright/test";
import type { FleetSummary, PrinterRead, PrinterSnapshot, PrinterStatus } from "@/types";
import {
  aFlashforgePrinter,
  aFleetCare,
  aMaintenanceLog,
  aPrinter,
  printerCares,
} from "../../src/test-support/factories";

import { collectPageProblems, useMockApi } from "./_setup";
import { collapseNavigationSidebar } from "../e2e-real/util";

useMockApi();

async function openRevisionFromLibrary(page: Page) {
  const card = page.getByRole("article").filter({
    has: page.getByRole("link", { name: "skadis_kitchen-roll_screw", exact: true }),
  });
  const print = card.getByRole("button", { name: "Print Rev 1", exact: true });
  await expect(async () => {
    await page.mouse.move(0, 0);
    await card.hover();
    await print.click({ timeout: 1_000 });
  }).toPass();
}

interface RoutedFarm {
  status: PrinterStatus;
}

/** One printer fed by two queued jobs: one assigned to it, one still unassigned. */
async function serveRoutedFarm(page: Page) {
  const farm: RoutedFarm = { status: "ready" };
  await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
  await page.route("**/api/v1/fleet/summary", async (route) => {
    const response = await route.fetch();
    const summary = await response.json();
    const active = farm.status !== "ready";
    await route.fulfill({
      response,
      json: {
        ...summary,
        printers: [
          {
            printer_id: 3,
            name: "ender",
            status: farm.status,
            current_job_name: active ? "live-print.gcode" : null,
            progress: active ? 0.35 : null,
          },
        ],
      },
    });
  });
  await page.route("**/api/v1/fleet/queue?**", async (route) => {
    const response = await route.fetch();
    const [job] = await response.json();
    await route.fulfill({
      response,
      json: [
        { ...job, state: "queued", display_name: "waiting.gcode" },
        {
          ...job,
          id: 157,
          state: "queued",
          printer_id: null,
          routing_strategy: "least_busy",
          display_name: "unassigned.gcode",
        },
      ],
    });
  });
  return farm;
}

const mapStation = (page: Page, name: RegExp) =>
  page.locator(".react-flow__node").getByRole("button", { name });

type FleetRow = FleetSummary["printers"][number];

function aFleetRow(printer: PrinterRead, override?: Partial<FleetRow>): FleetRow {
  return {
    printer_id: printer.id,
    name: printer.name,
    status: printer.status,
    group: printer.group,
    progress: null,
    loaded_slots: [],
    loaded_material_slots: [],
    nozzle_diameter_mm: null,
    telemetry: { nozzle_c: 22, bed_c: 22, part_fan_speed: 0 },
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
    ...override,
  };
}

const FEEDS = ["PLA", "PETG", "TPU"].map((material, index) => ({
  slot_key: `ams0-tray${index}`,
  label: `AMS tray ${index + 1}`,
  material_type: material,
  material_brand: null,
  spool_filament_id: null,
  color_hex: "#2F5D50",
  spool_id: null,
  spool_name: null,
  remain_percent: 60,
}));

async function serveMixedFleet(page: Page) {
  const queued = aPrinter({ id: 1, name: "Queued feeder", group: "Lab", status: "printing" });
  const feeder = aPrinter({ id: 2, name: "Idle feeder", group: "Lab" });
  const monitor = aFlashforgePrinter({ id: 3, name: "Monitor", group: "Lab", status: "printing" });
  const offline = aPrinter({
    id: 4,
    name: "Offline printer with a workshop label that needs several lines",
    group: "Lab",
    status: "offline",
    last_error: "Connection refused",
  });
  const printers = [queued, feeder, monitor, offline];
  const supplies: Partial<FleetRow> = {
    loaded_material_slots: FEEDS,
    nozzle_diameter_mm: 0.4,
    power: {
      connection_name: "Home Assistant",
      health: "connected",
      watts: 120,
      observed_at: "2026-01-01T00:00:00Z",
    },
  };
  const job = { current_job_id: 7, current_job_name: "planter.gcode", progress: 0.4 };
  const summary: FleetSummary = {
    total_printers: printers.length,
    queued_jobs: 1,
    active_jobs: 2,
    draining_printers: 0,
    maintenance_printers: 0,
    attention_jobs: 0,
    printers: [
      aFleetRow(queued, { ...supplies, ...job, next_job_id: 8, next_job_name: "lid.gcode" }),
      aFleetRow(feeder, supplies),
      aFleetRow(monitor, job),
      aFleetRow(offline, { telemetry: null }),
    ],
  };
  await page.route("**/api/v1/printers", (route) => route.fulfill({ json: printers }));
  await page.route("**/api/v1/fleet/summary", (route) => route.fulfill({ json: summary }));
  await page.route("**/api/v1/printer-camera-access", (route) =>
    route.fulfill({ json: [queued.id, offline.id] }),
  );
}

function fleetCard(page: Page, name: string) {
  return page.getByRole("article").filter({ has: page.getByRole("link", { name, exact: true }) });
}

async function boxOf(target: Locator) {
  const box = await target.boundingBox();
  if (!box) throw new Error("The measured element was not rendered");
  return { ...box, right: box.x + box.width, bottom: box.y + box.height };
}

/** The border the map draws around a machine that is printing. */
function printingMark(station: Locator) {
  return station.evaluate((element) => {
    const mark = getComputedStyle(element, "::after");
    return { drawn: mark.content !== "none", opacity: mark.opacity };
  });
}

test.describe("printer routes", () => {
  test("styles the Fleet group selector like the Library sort picker", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const sort = page.getByRole("combobox", { name: "Sort models" });
    await expect(sort).toBeVisible();
    const surface = await sort.evaluate((element) => getComputedStyle(element).backgroundColor);

    await page.goto("/printers");
    const group = page.getByRole("combobox", { name: "Group", exact: true });
    await expect(group).toHaveCSS("background-color", surface);
    await expect(group).not.toHaveCSS("border-top-color", "rgba(0, 0, 0, 0)");
    await expect(group).toHaveCSS("border-radius", "6px");
  });

  test("shows a keyboard focus outline on the Fleet group selector", async ({ page }) => {
    await page.goto("/printers");
    await page.getByRole("button", { name: "Group printers" }).focus();
    await page.keyboard.press("Tab");
    const group = page.getByRole("combobox", { name: "Group", exact: true });

    await expect(group).toBeFocused();
    await expect(group).toHaveCSS("outline-style", "solid");
    await expect(group).toHaveCSS("outline-width", "2px");
  });

  test("identifies the Fleet group filter without a separate visible label", async ({ page }) => {
    await page.goto("/printers");
    const group = page.getByRole("combobox", { name: "Group", exact: true });
    await expect(group).toBeVisible();
    await expect(group.locator("option:checked")).toHaveText("All groups");
    await expect(page.getByText("Group", { exact: true })).toHaveCount(0);
  });

  test("uses the shared dropdown trigger for the print destination", async ({ page }) => {
    await page.goto("/models/1?tab=revisions");
    await page.getByRole("button", { name: "Prepare print", exact: true }).first().click();
    const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
    const destination = dialog.getByRole("button", { name: "Destination", exact: true });

    await expect(destination).not.toHaveCSS("border-top-color", "rgba(0, 0, 0, 0)");
    await expect(destination).toHaveCSS("border-radius", "6px");
    await destination.click();
    await expect(page.getByRole("dialog", { name: "Destination", exact: true })).toBeVisible();
  });

  test("remembers the grouped Fleet layout", async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
    await page.route("**/api/v1/printers", (route) =>
      route.fulfill({
        json: [
          aPrinter({ id: 1, name: "Lab Voron", group: "Lab", status: "error" }),
          aPrinter({ id: 2, name: "Lab P1S", group: "Lab", status: "ready" }),
          aPrinter({ id: 3, name: "Demo printer", group: "Routing demo", status: "ready" }),
          aPrinter({ id: 4, name: "Standalone printer", group: null, status: "ready" }),
        ],
      }),
    );
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    const toggle = page.getByRole("button", { name: "Group printers", exact: true });
    const lab = page.getByRole("region", { name: "Lab", exact: true });
    const demo = page.getByRole("region", { name: "Routing demo", exact: true });
    const ungrouped = page.getByRole("region", { name: "Ungrouped", exact: true });

    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await expect(lab).toHaveCount(0);
    await toggle.click();
    await expect(lab.getByRole("link", { name: "Lab Voron" })).toBeVisible();
    await expect(lab.getByRole("link", { name: "Lab P1S" })).toBeVisible();
    await expect(demo.getByRole("link", { name: "Demo printer" })).toBeVisible();
    await expect(ungrouped.getByRole("link", { name: "Standalone printer" })).toBeVisible();
    await expect(lab).toHaveCSS("border-top-style", "dotted");
    await expect(lab).toHaveCSS("border-top-width", "2px");
    const frame = await lab.boundingBox();
    const nextFrame = await demo.boundingBox();
    const lastCard = await lab.getByRole("article").last().boundingBox();
    const label = await lab.getByRole("heading", { name: "Lab 2" }).boundingBox();
    if (!frame || !nextFrame || !lastCard || !label)
      throw new Error("The group frame, label or card was missing");
    const inset = frame.x + frame.width - (lastCard.x + lastCard.width);
    expect(inset).toBeGreaterThan(8);
    expect(inset).toBeLessThan(24);
    expect(Math.abs(label.y + label.height / 2 - frame.y)).toBeLessThanOrEqual(2);
    expect(lastCard.y - frame.y).toBeLessThan(24);
    expect(nextFrame.y).toBe(frame.y);
    expect(nextFrame.x).toBeGreaterThan(frame.x + frame.width);
    await page.screenshot({ path: testInfo.outputPath("grouped-printer-fleet.png") });

    await page.getByRole("combobox", { name: "Group", exact: true }).selectOption({ label: "Lab" });
    await expect(lab.getByRole("link", { name: "Lab Voron" })).toBeVisible();
    await expect(demo).toHaveCount(0);
    await page.reload();
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await expect(lab.getByRole("link", { name: "Lab Voron" })).toBeVisible();
    await expect(ungrouped).toHaveCount(0);
    await page
      .getByRole("combobox", { name: "Group", exact: true })
      .selectOption({ label: "All groups" });
    await expect(ungrouped.getByRole("link", { name: "Standalone printer" })).toBeVisible();
    await toggle.click();
    await expect(ungrouped).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Standalone printer" })).toBeVisible();
  });

  test("preserves destination usability across send modes", async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.route("**/api/v1/printers", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        response,
        json: [
          ...(await response.json()),
          aPrinter({ id: 77, name: "Workshop printer", group: "Workshop" }),
        ],
      });
    });
    await page.route("**/api/v1/models/1", async (route) => {
      const response = await route.fetch();
      const model = await response.json();
      const revision = model.files.find(
        (file: { file_type: string }) => file.file_type === "gcode",
      );
      revision.original_filename = "workshop-case.gcode.3mf";
      await route.fulfill({ response, json: model });
    });
    await page.route("**/api/v1/files/*/gcode-plates", (route) =>
      route.fulfill({
        json: {
          plates: [1, 2],
          identities: [
            { number: 1, name: "Enclosure base", object_count: 1 },
            { number: 2, name: "Enclosure lid and mounting clips", object_count: 3 },
          ],
          plate_metadata: [
            {
              number: 1,
              metadata: { estimated_time_s: 6480, filament_weight_g: 97.4, filament_cost: null },
            },
            {
              number: 2,
              metadata: { estimated_time_s: 2820, filament_weight_g: 38.2, filament_cost: null },
            },
          ],
        },
      }),
    );
    await page.goto("/");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    await openRevisionFromLibrary(page);
    const direct = page.getByRole("dialog", { name: /^Send Rev/ });
    await direct.getByRole("radio", { name: /^Plate 02/ }).check();
    const firstFrame = (await direct.boundingBox())!;
    const firstFooter = (await direct.getByRole("button", { name: "Cancel" }).boundingBox())!;
    const mode = direct.getByRole("radio", { name: "Add to queue", exact: true });
    const firstSwitch = (await mode.boundingBox())!;
    const start = direct.getByRole("checkbox", { name: "Start print immediately" });
    await expect(start).toHaveCSS("width", "24px");
    await expect(start).toHaveCSS("height", "24px");
    const directDestination = direct.getByRole("button", { name: "Destination", exact: true });
    await directDestination.click();
    const picker = page.getByRole("dialog", { name: "Destination", exact: true });
    const search = picker.getByRole("combobox", { name: "Search" });
    await expect(search).toBeFocused();
    const searchBox = (await search.boundingBox())!;
    const pickerBox = (await picker.boundingBox())!;
    expect(searchBox.x - pickerBox.x).toBeGreaterThanOrEqual(8);
    await search.fill("Workshop");
    const workshop = picker.getByRole("option", { name: /^Workshop printer/ });
    await workshop.click();
    await expect(workshop).toHaveAttribute("aria-selected", "true");
    await picker.getByRole("button", { name: "Done", exact: true }).click();
    const directSelection = await directDestination.innerText();
    expect(directSelection).toContain("Workshop printer");
    expect(
      await direct
        .locator(".queue-compose-body")
        .evaluate((body) => body.scrollHeight - body.clientHeight),
    ).toBeLessThanOrEqual(1);

    await mode.click();
    const queue = page.getByRole("dialog", { name: "Add to queue", exact: true });
    expect(await queue.boundingBox()).toEqual(firstFrame);
    const queueFooter = (await queue.getByRole("button", { name: "Cancel" }).boundingBox())!;
    expect(queueFooter.y).toBeCloseTo(firstFooter.y, 0);
    const queueSwitch = (await queue
      .getByRole("radio", { name: "Add to queue", exact: true })
      .boundingBox())!;
    expect(queueSwitch.y).toBeCloseTo(firstSwitch.y, 0);
    const compatibility = queue.getByRole("checkbox", {
      name: "Allow material or nozzle mismatch",
    });
    await expect(compatibility).toHaveCSS("width", "24px");
    await expect(compatibility).toHaveCSS("height", "24px");
    await queue.getByRole("radio", { name: "Group", exact: true }).click();
    const group = queue.getByRole("button", { name: "Target group", exact: true });
    await expect(group).toContainText("Any group");
    await group.click();
    await page.getByRole("option", { name: "Workshop", exact: true }).click();
    await expect(group).toContainText("Workshop");
    await queue.getByRole("radio", { name: "One printer", exact: true }).click();
    const queuedDestination = queue.getByRole("button", { name: "Printer", exact: true });
    await queuedDestination.click();
    const printers = page.getByRole("dialog", { name: "Printer", exact: true });
    await expect(printers.getByRole("option")).toHaveCount(2);
    await printers.getByRole("option", { name: /^Workshop printer/ }).click();
    await expect(printers).toHaveCount(0);
    await expect(queuedDestination).toContainText("Workshop printer");
    await expect(queuedDestination).toBeFocused();
    await expect(queue.getByRole("radio", { name: /^Plate 02/ })).toBeChecked();
    await expect(compatibility).toBeInViewport({ ratio: 1 });

    await queue.getByRole("radio", { name: "Send now", exact: true }).click();
    await expect(directDestination).toHaveText(directSelection);
  });

  test("keeps the queue dialog consistent across entry points", async ({ page }) => {
    await page.route("**/api/v1/printers", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        response,
        json: [...(await response.json()), aPrinter({ id: 77, name: "Workshop printer" })],
      });
    });
    await page.route("**/api/v1/fleet/compatibility", async (route) => {
      const asked: { file_id: number } = route.request().postDataJSON();
      await route.fulfill({
        json: {
          file_id: asked.file_id,
          sliced_for: null,
          requirements: [],
          nozzle_diameter_mm: null,
          printers: [
            {
              printer_id: 77,
              verdict: "unknown",
              reasons: ["printer_material_unknown"],
              missing_materials: [],
              color_advisories: [],
              compatibility_confirmation: null,
            },
          ],
        },
      });
    });
    const boxes = [];
    for (const route of ["/", "/printers?tab=queue"]) {
      await page.goto(route);
      const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
      if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
      await expect(sidebar).toHaveAttribute("aria-expanded", "false");
      if (route === "/") {
        await openRevisionFromLibrary(page);
        await page.getByRole("radio", { name: "Add to queue", exact: true }).click();
      } else {
        await page.getByRole("button", { name: "Add to queue", exact: true }).first().click();
      }
      const dialog = page.getByRole("dialog", { name: "Add to queue", exact: true });
      await expect.poll(async () => (await dialog.boundingBox())?.width).toBe(880);
      boxes.push(await dialog.boundingBox());
      await expect(dialog.getByRole("radio", { name: "One printer", exact: true })).toBeChecked();
      const destination = dialog.getByRole("button", { name: "Printer", exact: true });
      await destination.click();
      await page
        .getByRole("dialog", { name: "Printer", exact: true })
        .getByRole("option", { name: /^Workshop printer\b/ })
        .click();
      await expect(destination).toContainText("Workshop printer");
      await expect(dialog.getByRole("spinbutton", { name: "Copies" })).toHaveValue("1");
      await dialog.getByRole("radio", { name: "Rush", exact: true }).check();
      const mismatch = dialog.getByRole("checkbox", {
        name: "Allow material or nozzle mismatch",
      });
      await mismatch.click();
      await expect(mismatch).toBeChecked();
      const submit = dialog.getByRole("button", { name: "Add to queue", exact: true });
      await expect(submit).toBeInViewport();
      if (route === "/") {
        await expect(submit).toHaveAccessibleDescription(
          /^Goes ahead of the prints that are not urgent/,
        );
        const receipt = page.waitForRequest(
          (request) => request.method() === "POST" && request.url().endsWith("/api/v1/fleet/queue"),
        );
        await submit.click();
        expect((await receipt).postDataJSON()).toMatchObject({
          strategy: "manual",
          printer_id: 77,
          priority: "rush",
          compatibility_policy: "allow_mismatch",
        });
      } else {
        await expect(submit).toBeDisabled();
        await expect(submit).toHaveAccessibleDescription("Choose a model to continue.");
        await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
      }
      await expect(dialog).toHaveCount(0);
    }
    expect(boxes[1]).toEqual(boxes[0]);
  });

  test("shares one visible radio control across print workflows", async ({ page }) => {
    const scenarios = [
      ["/models/1?tab=history", "Record result", "Observed outcome", "Success", "Failed"],
      ["/printers?tab=queue", "Add to queue", "Priority", "Normal", "Rush"],
    ];
    for (const [route, action, group, initial, next] of scenarios) {
      await page.goto(route);
      const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
      if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
      await expect(sidebar).toHaveAttribute("aria-expanded", "false");
      await page.getByRole("button", { name: action, exact: true }).first().click();
      const options = page.getByRole("dialog").getByRole("group", { name: group, exact: true });
      const radio = options.getByRole("radio", { name: initial, exact: true });
      if (group === "Observed outcome") await radio.check();
      await expect(radio).toBeChecked();
      await expect(radio).toHaveCSS("opacity", "1");
      await expect(radio).toHaveCSS("width", "16px");
      await radio.focus();
      await page.keyboard.press("ArrowRight");
      const selected = options.getByRole("radio", { name: next, exact: true });
      await expect(selected).toBeChecked();
      await expect(selected).toBeFocused();
      await expect(radio).not.toBeChecked();
      await page.keyboard.press("Escape");
    }
  });

  for (const theme of ["dark", "light"] as const) {
    test(`shows a readable compatibility checkbox in ${theme} mode`, async ({ page }) => {
      await page.addInitScript((mode) => localStorage.setItem("printstash.theme", mode), theme);
      await page.goto("/printers?tab=queue");
      const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
      if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
      await expect(sidebar).toHaveAttribute("aria-expanded", "false");
      await page.getByRole("button", { name: "Add to queue", exact: true }).first().click();
      const dialog = page.getByRole("dialog", { name: "Add to queue" });
      const label = "Allow material or nozzle mismatch";
      const checkbox = dialog.getByRole("checkbox", { name: label });
      await expect(checkbox).toBeVisible();
      await expect(checkbox).not.toBeChecked();
      await expect(checkbox).toHaveCSS("width", "24px");
      await expect(checkbox).toHaveCSS("height", "24px");

      await dialog.getByText(label, { exact: true }).click();
      await expect(checkbox).toBeChecked();

      await checkbox.press("Space");
      await expect(checkbox).toBeFocused();
      await expect(checkbox).not.toBeChecked();
    });
  }

  test("fits a long saved revision through the queue selection flow", async ({ page }) => {
    const name = "ContinuousWorkshopModel".repeat(9);
    const label = "ContinuousRevisionLabel".repeat(5);
    await page.route("**/api/v1/models/page?**", async (route) => {
      const response = await route.fetch();
      const result = await response.json();
      result.items = result.items.map((item: { id: number }) =>
        item.id === 1 ? { ...item, name } : item,
      );
      await route.fulfill({ response, json: result });
    });
    await page.route("**/api/v1/models/1", async (route) => {
      const response = await route.fetch();
      const model = await response.json();
      model.name = name;
      model.files[1].revision_label = label;
      model.files.push(
        ...Array.from({ length: 11 }, (_, index) => ({
          ...model.files[1],
          id: 100 + index,
          gcode_revision_number: 2 + index,
          revision_label: null,
          original_filename: `other-part-${index + 1}.gcode`,
        })),
      );
      await route.fulfill({ response, json: model });
    });
    await page.setViewportSize({ width: 800, height: 650 });
    await page.goto("/printers?tab=queue");
    await page.getByRole("button", { name: "Add to queue", exact: true }).first().click();
    await page.getByRole("button", { name: "Model", exact: true }).click();
    const picker = page.getByRole("dialog", { name: "Model", exact: true });
    await picker.getByRole("button", { name, exact: true }).click();
    await picker.getByRole("searchbox", { name: "Search revisions" }).fill(label);
    const revision = picker.getByRole("button", { name: new RegExp(label) });
    await expect(revision).toBeVisible();
    await expect
      .poll(() => revision.evaluate((element) => element.scrollWidth - element.clientWidth))
      .toBeLessThanOrEqual(1);
    await revision.click();
    await expect(picker).toBeHidden();
    const dialog = page.getByRole("dialog", { name: "Add to queue" });
    await expect(dialog.getByRole("button", { name: "Model", exact: true })).toContainText(name);
    await expect
      .poll(() =>
        dialog.locator(".queue-compose-body").evaluate((element) => {
          return element.scrollWidth - element.clientWidth;
        }),
      )
      .toBeLessThanOrEqual(1);
    await expect(dialog.getByRole("button", { name: "Add to queue" })).toBeInViewport();
  });

  test("printer list route loads configured printers through the frontend proxy", async ({
    page,
  }) => {
    const problems = await collectPageProblems(page);

    await page.goto("/printers");

    await expect(page.getByRole("heading", { name: "Printers" })).toBeVisible();
    await expect(page.getByRole("link", { name: /ender/i })).toBeVisible();
    await expect(page.getByText(/^Moonraker(?: ·.*)?$/)).toBeVisible();
    await expect(page.getByText("ready", { exact: true }).first()).toBeVisible();
    await expect(page.getByLabel("Fleet summary").getByText("Ready")).toBeVisible();
    await expect(page.getByText("No printers configured yet.")).toHaveCount(0);
    await expect(page.getByText("Failed to fetch")).toHaveCount(0);
    await expect(page.getByText("This page could not be found")).toHaveCount(0);
    expect(problems).toEqual([]);
  });

  for (const theme of ["dark", "light"] as const) {
    test(`uses a theme-appropriate printer artwork background in ${theme} mode`, async ({
      page,
    }) => {
      await page.addInitScript((mode) => {
        localStorage.setItem("printstash.theme", mode);
        localStorage.setItem("printstash.printer-card.show-image", "true");
      }, theme);
      await page.route("**/api/v1/printers", async (route) => {
        const response = await route.fetch();
        const [printer] = await response.json();
        await route.fulfill({ response, json: [{ ...printer, model_name: "Bambu Lab P1S" }] });
      });
      await page.goto("/printers");
      const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
      if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
      const artwork = page.getByRole("img", { name: "Bambu Lab P1S printer" });
      await expect(artwork).toBeVisible();
      const pane = artwork.locator("..");
      await pane.screenshot({ path: test.info().outputPath(`printer-artwork-${theme}.png`) });
      const color = await page.evaluate((mode) => {
        const sample = document.createElement("div");
        sample.style.backgroundColor =
          mode === "dark" ? "var(--muted)" : "var(--preview-image-matte)";
        document.body.append(sample);
        const value = getComputedStyle(sample).backgroundColor;
        sample.remove();
        return value;
      }, theme);
      await expect(pane).toHaveCSS("background-color", color);
    });
  }

  test("uses the destructive tone for printer errors on the farm map", async ({ page }) => {
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const summary = await response.json();
      await route.fulfill({
        response,
        json: {
          ...summary,
          printers: [{ printer_id: 3, name: "ender", status: "error", drain_mode: true }],
        },
      });
    });
    await page.goto("/printers?tab=queue");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    const node = mapStation(page, /ender Error/);
    await expect(node).toBeVisible();
    const error = node.getByText("Error", { exact: true });
    const destructive = await error.evaluate((element) => {
      const swatch = document.createElement("span");
      swatch.style.color = "color-mix(in srgb, var(--destructive) 55%, var(--foreground))";
      element.append(swatch);
      const color = getComputedStyle(swatch).color;
      swatch.remove();
      return color;
    });
    await expect(error).toHaveCSS("color", destructive);
  });

  test("updates the Fleet card when a print starts without manual refresh", async ({ page }) => {
    let printing = false;
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const summary = await response.json();
      await route.fulfill({
        response,
        json: {
          ...summary,
          printers: [
            {
              printer_id: 3,
              name: "ender",
              status: printing ? "printing" : "ready",
              current_job_name: printing ? "live-print.gcode" : null,
              progress: printing ? 0.35 : null,
              loaded_slots: [],
            },
          ],
        },
      });
    });
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    const card = page.getByRole("article").filter({
      has: page.getByRole("link", { name: "ender", exact: true }),
    });
    await expect(card.getByText("No active print")).toBeVisible();
    printing = true;
    await expect(card.getByText("live-print.gcode", { exact: true })).toBeVisible();
    await expect(card.getByText("printing", { exact: true })).toBeVisible();
    await expect(card.getByText("35%", { exact: true })).toBeVisible();
    printing = false;
    await expect(card.getByText("ready", { exact: true })).toBeVisible();
    await expect(card.getByText("No active print")).toBeVisible();
  });

  test("keeps Fleet card heights stable through a print", async ({ page }, testInfo) => {
    let printing = false;
    const printers = [
      aPrinter({ id: 1, name: "Klipper Lab", group: "Lab" }),
      aPrinter({ id: 2, name: "Bambu Lab", group: "Lab" }),
      aPrinter({ id: 3, name: "Bambu AMS", group: "Routing demo" }),
      aPrinter({ id: 4, name: "Klipper PLA", group: "Routing demo" }),
    ];
    await page.addInitScript(() => localStorage.setItem("printstash.theme", "dark"));
    await page.route("**/api/v1/printers", (route) => route.fulfill({ json: printers }));
    await page.route("**/api/v1/fleet/summary", (route) => {
      const summary: FleetSummary = {
        total_printers: printers.length,
        queued_jobs: 0,
        active_jobs: Number(printing),
        draining_printers: 0,
        maintenance_printers: 0,
        attention_jobs: 0,
        printers: printers.map((printer) => {
          const active = printer.id === 3 && printing;
          return {
            printer_id: printer.id,
            name: printer.name,
            status: active ? "printing" : "ready",
            group: printer.group,
            progress: active ? 0.6 : null,
            loaded_slots: ["PETG AMS tray 1"],
            nozzle_diameter_mm: 0.4,
            telemetry: { nozzle_c: 22, bed_c: active ? 55 : 22, part_fan_speed: active ? 1 : 0 },
            current_job_id: active ? 156 : null,
            current_job_name: active ? "poco-20axe-20v2_0.28mm_PLA_Generic.gcode" : null,
            current_priority: null,
            next_job_id: null,
            next_job_name: null,
            next_priority: null,
            drain_mode: false,
            maintenance: false,
            pending_operator_release: false,
            failure_suspected: false,
          };
        }),
      };
      return route.fulfill({ json: summary });
    });
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Group printers" }).click();

    const lab = page.getByRole("region", { name: "Lab", exact: true });
    const routing = page.getByRole("region", { name: "Routing demo", exact: true });
    const card = routing.getByRole("article").filter({
      has: page.getByRole("link", { name: "Bambu AMS", exact: true }),
    });
    await expect(card.getByText("No active print")).toBeVisible();
    await expect(card.getByText("0%", { exact: true })).toBeVisible();
    await page.mouse.move(0, 0);

    const measureHeights = async () => ({
      cards: await lab
        .getByRole("article")
        .or(routing.getByRole("article"))
        .evaluateAll((cards) => cards.map((element) => element.getBoundingClientRect().height)),
      frames: await lab
        .or(routing)
        .evaluateAll((groups) => groups.map((element) => element.getBoundingClientRect().height)),
    });
    const idle = await measureHeights();
    expect(new Set(idle.cards).size).toBe(1);
    expect(new Set(idle.frames).size).toBe(1);
    await page.screenshot({ path: testInfo.outputPath("fleet-ready.png") });

    printing = true;
    await expect(card.getByText("printing", { exact: true })).toBeVisible();
    await expect(card.getByText("60%", { exact: true })).toBeVisible();
    await expect(card.getByText("100%", { exact: true })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("fleet-printing.png") });
    expect(await measureHeights()).toEqual(idle);

    printing = false;
    await expect(card.getByText("No active print")).toBeVisible();
    expect(await measureHeights()).toEqual(idle);
  });

  for (const reducedMotion of ["no-preference", "reduce"] as const)
    test(`marks the live farm route with still indicators when motion is ${reducedMotion}`, async ({
      page,
    }, testInfo) => {
      await page.emulateMedia({ reducedMotion });
      const farm = await serveRoutedFarm(page);
      await page.goto("/printers?tab=queue");
      await collapseNavigationSidebar(page);
      const waiting = page.locator('.react-flow__node[data-id="job-156"]');
      const lastLane = page.locator('.react-flow__node[data-id="job-157"]');
      const machine = page.locator('.react-flow__node[data-id="printer-3"] .routing-station');
      const liveRoute = page.locator(
        '.routing-link-printing[data-id="dispatcher:printer-3"] .react-flow__edge-path',
      );
      await expect(waiting).toBeVisible();
      await expect(mapStation(page, /ender Ready/)).toBeVisible();
      await expect(liveRoute).toHaveCount(0);
      expect((await printingMark(machine)).drawn).toBe(false);

      farm.status = "printing";
      await expect(mapStation(page, /ender Printing/)).toBeVisible();
      await expect(waiting).toBeVisible();
      await expect(machine.getByRole("progressbar", { name: "Progress" })).toHaveJSProperty(
        "value",
        0.35,
      );

      const possible = page.locator(
        '.routing-link-possible[data-id="rule-157:printer-3"] .react-flow__edge-path',
      );
      await expect(possible).toHaveCount(0);
      await lastLane.getByRole("button").click();
      await expect(possible).toHaveCount(1);

      // The route keeps its own line next to an assigned and a registered one.
      const lines = await Promise.all(
        [
          liveRoute,
          page.locator('.routing-link-assigned[data-id="job-156:rule-156"] .react-flow__edge-path'),
          possible,
        ].map((path) => path.evaluate((element) => getComputedStyle(element).strokeDasharray)),
      );
      expect(new Set(lines).size).toBe(3);
      expect(await printingMark(machine)).toEqual({ drawn: true, opacity: "1" });

      // State changes may ease in once; nothing may keep running after them.
      const stage = page.locator(".routing-stage");
      await expect
        .poll(() => stage.evaluate((map) => map.getAnimations({ subtree: true }).length))
        .toBe(0);
      const frames = await stage.evaluate(async (map) => {
        const route = map.querySelector(".routing-link-printing .react-flow__edge-path");
        const station = map.querySelector('[data-printing="true"]');
        if (!route || !station) throw new Error("The printing route left the map while sampled");
        const seen = new Set<string>();
        for (let frame = 0; frame < 60; frame++) {
          await new Promise(requestAnimationFrame);
          seen.add(
            [
              getComputedStyle(route).strokeDashoffset,
              getComputedStyle(station, "::after").opacity,
            ].join(),
          );
        }
        return [...seen];
      });
      expect(frames).toHaveLength(1);

      await expect
        .poll(() =>
          lastLane.evaluate((node) => {
            const map = node.closest(".react-flow");
            return (
              !!map && node.getBoundingClientRect().bottom <= map.getBoundingClientRect().bottom
            );
          }),
        )
        .toBe(true);
      await page.screenshot({ path: testInfo.outputPath("live-farm-routing.png") });
      farm.status = "ready";
      await expect(liveRoute).toHaveCount(0);
      expect((await printingMark(machine)).drawn).toBe(false);
    });

  test("drops the printing indicators when the machine pauses", async ({ page }) => {
    const farm = await serveRoutedFarm(page);
    farm.status = "printing";
    await page.goto("/printers?tab=queue");
    await collapseNavigationSidebar(page);
    const machine = page.locator('.react-flow__node[data-id="printer-3"] .routing-station');
    await expect(page.locator(".routing-link-printing")).toHaveCount(2);

    farm.status = "paused";
    await expect(mapStation(page, /ender paused/i)).toBeVisible();
    await expect(page.locator(".routing-link-printing")).toHaveCount(0);
    await expect(page.locator('[data-id="dispatcher:printer-3"]')).toHaveClass(
      /routing-link-assigned/,
    );
    expect((await printingMark(machine)).drawn).toBe(false);
    await expect(machine.getByRole("progressbar", { name: "Progress" })).toHaveJSProperty(
      "value",
      0.35,
    );
  });

  test("opens a printing station from the keyboard with a visible focus outline", async ({
    page,
  }) => {
    const farm = await serveRoutedFarm(page);
    farm.status = "printing";
    await page.goto("/printers?tab=queue");
    await collapseNavigationSidebar(page);
    const machine = mapStation(page, /ender Printing/);
    await expect(machine).toBeVisible();
    await machine.focus();
    await page.keyboard.press("Shift+Tab");
    await expect(machine).not.toBeFocused();
    await page.keyboard.press("Tab");

    await expect(machine).toBeFocused();
    await expect(machine).toHaveCSS("outline-style", "solid");
    await expect(machine).toHaveCSS("outline-width", "2px");
    await page.keyboard.press("Enter");
    await expect(machine).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("complementary", { name: "Route inspector" })).toContainText(
      "live-print.gcode",
    );
  });

  test("keeps printer names at reading size on the map of a large farm", async ({ page }) => {
    const printers = Array.from({ length: 24 }, (_, index) =>
      aPrinter({ id: index + 1, name: `Rack ${index + 1}` }),
    );
    const [first, last] = [printers[0], printers[23]];
    await page.route("**/api/v1/printers", (route) => route.fulfill({ json: printers }));
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const rows = printers.map((printer) => aFleetRow(printer));
      await route.fulfill({ response, json: { ...(await response.json()), printers: rows } });
    });
    await page.goto("/printers?tab=queue");
    await collapseNavigationSidebar(page);
    const map = page.locator(".routing-scroll");
    const name = map.getByText(first.name, { exact: true });
    await expect(name).toBeInViewport({ ratio: 1 });
    const drawnSize = await name.evaluate(
      (element: HTMLElement) =>
        (parseFloat(getComputedStyle(element).fontSize) * element.getBoundingClientRect().height) /
        element.offsetHeight,
    );
    expect(drawnSize).toBeGreaterThanOrEqual(12);

    const end = map.getByRole("button", { name: `${last.name} Ready`, exact: true });
    await end.scrollIntoViewIfNeeded();
    await expect(end).toBeInViewport({ ratio: 0.99 });
  });

  test("opens the queue in the view chosen last", async ({ page }) => {
    await serveRoutedFarm(page);
    await page.goto("/printers?tab=queue");
    const routing = page.getByRole("region", { name: "Farm routing" });
    const map = routing.getByRole("button", { name: "Map", exact: true });
    const table = routing.getByRole("button", { name: "Table", exact: true });
    await expect(map).toHaveAttribute("aria-pressed", "true");
    await table.click();

    await page.reload();

    await expect(table).toHaveAttribute("aria-pressed", "true");
    await expect(routing.getByRole("table", { name: "Farm dispatch" })).toBeVisible();
  });

  test("colors the fleet counts that need an operator’s attention", async ({ page }) => {
    await page.route("**/api/v1/printers", async (route) => {
      const response = await route.fetch();
      const [printer] = await response.json();
      await route.fulfill({ response, json: [{ ...printer, status: "error" }] });
    });
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const summary: FleetSummary = await response.json();
      const printers = summary.printers.map((row) => ({ ...row, status: "error" }));
      await route.fulfill({ response, json: { ...summary, printers } });
    });
    await page.goto("/printers");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    const fleet = page.getByRole("region", { name: "Fleet summary" });
    const attention = fleet
      .getByRole("button", { name: "1 Needs attention" })
      .getByText("1", { exact: true });
    const ready = fleet.getByRole("button", { name: "0 Ready" }).getByText("0", { exact: true });
    await expect(attention).toBeVisible();
    await expect(ready).toBeVisible();
    expect(await attention.evaluate((element) => getComputedStyle(element).color)).not.toBe(
      await ready.evaluate((element) => getComputedStyle(element).color),
    );
  });

  test("keeps the fleet counts on one line", async ({ page }) => {
    await serveMixedFleet(page);
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    const counts = page.getByRole("region", { name: "Fleet summary" });
    const cells = counts.getByRole("button", {
      name: /(Ready|Active jobs|Queued jobs|Needs attention)$/,
    });
    await expect(cells).toHaveCount(4);

    const layout = await cells.evaluateAll((elements) =>
      elements.map((element) => ({
        digits: element.children[0].getBoundingClientRect().top,
        label: element.children[1].getBoundingClientRect().top,
        rule: getComputedStyle(element).borderTopWidth,
      })),
    );

    expect(new Set(layout.map((cell) => JSON.stringify(cell))).size).toBe(1);
    expect(layout[0].rule).toBe("0px");
  });

  test("divides the fleet counts into two rows in a narrow panel", async ({ page }) => {
    await serveMixedFleet(page);
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    const counts = page.getByRole("region", { name: "Fleet summary" });

    await counts.evaluate((element) => {
      element.style.width = "24rem";
    });

    const cells = counts.getByRole("button", {
      name: /(Ready|Active jobs|Queued jobs|Needs attention)$/,
    });
    await expect
      .poll(() =>
        cells.evaluateAll((elements) =>
          elements.map((element) => {
            const style = getComputedStyle(element);
            return `${style.borderTopWidth} ${style.borderLeftWidth}`;
          }),
        ),
      )
      .toEqual(["0px 0px", "0px 1px", "1px 0px", "1px 1px"]);
  });

  for (const layout of [
    { name: "ungrouped", grouped: "false" },
    { name: "grouped", grouped: "true" },
  ]) {
    test(`gives every ${layout.name} card the same size, whatever it reports`, async ({
      page,
    }, testInfo) => {
      await serveMixedFleet(page);
      await page.addInitScript(
        (grouped) => localStorage.setItem("printstash.fleet.group-printers", grouped),
        layout.grouped,
      );
      await page.goto("/printers");
      await collapseNavigationSidebar(page);
      const cards = page.getByRole("article");
      await expect(cards).toHaveCount(4);
      await expect(cards.getByText("Can’t reach this printer")).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath(`fleet-${layout.name}.png`) });

      const sizes = await cards.evaluateAll((elements) =>
        elements.map((element) => {
          const { width, height } = element.getBoundingClientRect();
          return { width: Math.round(width), height, spills: element.scrollHeight > height };
        }),
      );

      expect(sizes).toEqual(sizes.map(() => ({ ...sizes[0], height: 226, spills: false })));
    });
  }

  test("lines up the foot of every card in a row", async ({ page }) => {
    await serveMixedFleet(page);
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    const feet = page.getByRole("article").locator("footer");
    await expect(feet).toHaveCount(4);

    const tops = await feet.evaluateAll((elements) =>
      elements.map((element) => element.getBoundingClientRect().top),
    );

    expect(tops).toEqual(tops.map(() => tops[0]));
  });

  test("keeps the printer status in the top right corner of every card", async ({ page }) => {
    await serveMixedFleet(page);
    await page.goto("/printers");
    await collapseNavigationSidebar(page);
    await expect(page.getByRole("button", { name: /^View camera for/ })).toHaveCount(2);

    const corners = await Promise.all(
      [
        ["Queued feeder", "printing"],
        ["Idle feeder", "ready"],
        ["Monitor", "printing"],
        ["Offline printer with a workshop label that needs several lines", "offline"],
      ].map(async ([name, status]) => {
        const card = fleetCard(page, name);
        const frame = await boxOf(card);
        const badge = await boxOf(card.getByText(status, { exact: true }).locator(".."));
        return { top: badge.y - frame.y, right: frame.right - badge.right };
      }),
    );

    expect(corners).toEqual(corners.map(() => ({ top: 15, right: 17 })));
  });

  test("fleet cards contain telemetry when a job has a long filename", async ({ page }) => {
    const currentJob = `workshop-${"continuous-filename-".repeat(10)}.gcode.3mf`;
    await page.addInitScript(() =>
      localStorage.setItem("printstash.printer-card.show-image", "true"),
    );
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const summary = await response.json();
      await route.fulfill({
        response,
        json: {
          ...summary,
          printers: [
            ...summary.printers.filter(
              (printer: { printer_id: number }) => printer.printer_id !== 3,
            ),
            {
              printer_id: 3,
              status: "ready",
              current_job_id: 1,
              current_job_name: currentJob,
              progress: 0.37,
              telemetry: { nozzle_c: 218, bed_c: 65, part_fan_speed: 0.7 },
              nozzle_diameter_mm: 0.4,
              loaded_slots: [],
            },
          ],
        },
      });
    });
    await page.route("**/api/v1/printers", async (route) => {
      const response = await route.fetch();
      const [printer] = await response.json();
      await route.fulfill({
        response,
        json: [
          { ...printer, model_name: "Creality Ender 3" },
          { ...printer, id: 4, name: "Workshop Bambu", model_name: "Bambu Lab P1S" },
        ],
      });
    });
    await page.goto("/printers");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await toggle.getAttribute("aria-expanded")) === "false") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");

    const card = page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "ender", exact: true }) });
    const job = card.getByText(currentJob, { exact: true });
    const temperature = card.getByText("218 °C", { exact: true });
    await expect(job).toHaveAttribute("title", currentJob);
    await expect(temperature).toBeVisible();
    const summary = page.getByRole("region", { name: "Fleet summary", exact: true });
    const lastCard = page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "Workshop Bambu", exact: true }) });

    for (const width of [1920, 1280, 720]) {
      if (width === 720) await toggle.click();
      await page.setViewportSize({ width, height: width === 1920 ? 1080 : 780 });
      await expect
        .poll(() => card.evaluate((element) => element.scrollWidth - element.clientWidth))
        .toBeLessThanOrEqual(1);
      const cardBox = (await card.boundingBox())!;
      const temperatureBox = (await temperature.boundingBox())!;
      const summaryBox = (await summary.boundingBox())!;
      const lastCardBox = (await lastCard.boundingBox())!;
      expect(temperatureBox.x + temperatureBox.width).toBeLessThan(cardBox.x + cardBox.width);
      expect(lastCardBox.x + lastCardBox.width).toBeLessThanOrEqual(width);
      expect(summaryBox.x + summaryBox.width).toBeLessThanOrEqual(width);
      expect(summaryBox.y + summaryBox.height).toBeLessThan(cardBox.y);
    }
  });

  test("fleet cards open printers from the artwork or card body", async ({ page }) => {
    await page.addInitScript(() =>
      localStorage.setItem("printstash.printer-card.show-image", "true"),
    );
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      const summary = await response.json();
      await route.fulfill({
        response,
        json: {
          ...summary,
          printers: [
            {
              printer_id: 3,
              status: "ready",
              telemetry: { nozzle_c: 72, bed_c: 45, part_fan_speed: 0 },
              nozzle_diameter_mm: 0.4,
              loaded_slots: [],
              loaded_material_slots: [
                {
                  slot_key: "tool0",
                  label: "Front feed",
                  material_type: "PLA",
                  color_hex: "#4169E1",
                },
              ],
            },
          ],
        },
      });
    });
    await page.route("**/api/v1/printers", async (route) => {
      const response = await route.fetch();
      const [printer] = await response.json();
      await route.fulfill({
        response,
        json: [
          { ...printer, model_name: "Creality Ender 3" },
          { ...printer, id: 4, name: "Workshop Bambu", model_name: "Bambu Lab P1S" },
        ],
      });
    });
    await page.goto("/printers");
    const toggle = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#collections-pane")).toHaveCSS("width", "0px");

    const card = page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "ender", exact: true }) });
    const second = page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "Workshop Bambu" }) });
    const firstBox = await card.boundingBox();
    const secondBox = await second.boundingBox();
    expect(firstBox).not.toBeNull();
    expect(secondBox).not.toBeNull();
    expect(firstBox!.y).toBeCloseTo(secondBox!.y, 0);
    expect(firstBox!.width).toBeCloseTo(secondBox!.width, 0);
    expect(secondBox!.x + secondBox!.width).toBeLessThanOrEqual(1920);
    await expect(card.getByText("Image: OrcaSlicer")).toHaveCount(0);

    const art = card.getByRole("img");
    const fan = card.getByText("Fan", { exact: true });
    const image = await art.boundingBox();
    const identity = await card.getByRole("heading", { name: "ender" }).boundingBox();
    expect(image?.height).toBeGreaterThanOrEqual(120);
    expect(image!.width).toBeLessThan(firstBox!.width / 3);
    expect(image!.x + image!.width).toBeLessThan(identity!.x);
    expect(identity!.y).toBeLessThan(image!.y + image!.height);
    await page.mouse.move(image!.x + image!.width / 2, image!.y + image!.height / 2);
    await expect(art).not.toHaveCSS("translate", "none");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(art).toHaveCSS("translate", "none");
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.mouse.click(image!.x + image!.width / 2, image!.y + image!.height / 2);
    await expect(page).toHaveURL(/\/printers\/3$/);

    await page.goBack();
    await page
      .getByRole("article")
      .filter({ has: page.getByRole("link", { name: "ender", exact: true }) })
      .click({ button: "right" });
    await page.getByRole("menuitem", { name: "Edit connection", exact: true }).click();
    const settings = page.getByRole("dialog", { name: "Edit printer connection" });
    await expect(settings).toBeVisible();
    await expect(page).toHaveURL(/\/printers$/);
    await page.keyboard.press("Escape");
    await expect(settings).toBeHidden();

    await card.click({ button: "right" });
    await page.getByRole("menuitem", { name: "Set model", exact: true }).click();
    await expect(page.getByRole("dialog", { name: "Choose printer model" })).toBeVisible();
    await expect(page).toHaveURL(/\/printers$/);
    await page.keyboard.press("Escape");

    const link = card.getByRole("link", { name: "ender", exact: true });
    const newTab = page.context().waitForEvent("page");
    await link.click({ modifiers: ["ControlOrMeta"] });
    const opened = await newTab;
    await expect(opened).toHaveURL(/\/printers\/3$/);
    await opened.close();
    await expect(page).toHaveURL(/\/printers$/);

    await expect(fan).toBeVisible();
    await expect(card.getByText("0%", { exact: true })).toBeVisible();
    await expect(second.getByText("Fan")).toHaveCount(0);
    const reading = await fan.boundingBox();
    expect(reading).not.toBeNull();
    await page.mouse.click(reading!.x + reading!.width / 2, reading!.y + reading!.height / 2);
    await expect(page).toHaveURL(/\/printers\/3$/);

    await page.goBack();
    // A feed tile opens its details in place rather than leaving the fleet.
    const feed = await card.getByRole("button", { name: /Front feed/ }).boundingBox();
    expect(feed).not.toBeNull();
    await page.mouse.click(feed!.x + feed!.width / 2, feed!.y + feed!.height / 2);
    await expect(page.getByRole("dialog", { name: /Front feed/ })).toBeVisible();
    await expect(page).toHaveURL(/\/printers$/);
    await page.keyboard.press("Escape");

    await link.press("Enter");
    await expect(page).toHaveURL(/\/printers\/3$/);
  });

  test("printer detail route preserves the dynamic id and renders live status", async ({
    page,
  }) => {
    const problems = await collectPageProblems(page);

    await page.goto("/printers/3");

    await expect(page.getByRole("heading", { name: "ender" })).toBeVisible();
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByText(/^Moonraker · Last reading /)).toBeVisible();
    await expect(page.getByRole("heading", { name: "Temperatures", exact: true })).toBeVisible();
    await page.getByRole("tab", { name: "Settings" }).click();
    await expect(page.getByLabel("Name", { exact: true })).toBeVisible();
    const sections = page.getByRole("navigation", { name: "Settings sections" });
    await expect(sections.getByRole("button", { name: "Identity & routing" })).toBeVisible();
    const save = page.getByRole("button", { name: "Save changes", exact: true });
    await expect(save).toHaveCount(0);
    const printerName = page.getByLabel("Name");
    await printerName.fill("Workshop printer");
    await expect(save).toBeInViewport();
    await expect(page.getByText("Unsaved changes", { exact: true })).toBeVisible();
    await save.click();
    await expect(page.getByRole("heading", { name: "Workshop printer" })).toBeVisible();
    await expect(page).toHaveURL(/\/printers\/3\?tab=settings$/);
    await page.reload();
    await expect(page.getByRole("heading", { name: "Workshop printer" })).toBeVisible();
    await expect(page.getByRole("tab", { name: "Settings" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await page.getByRole("tab", { name: "Files" }).click();
    await expect(page.getByRole("complementary", { name: "Selected file" })).toContainText(
      "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
    );
    await expect(page.getByText("Failed to fetch")).toHaveCount(0);
    await expect(page.getByText("This page could not be found")).toHaveCount(0);
    await expect(page).toHaveURL(/\/printers\/3\?tab=files$/);
    await page.goBack();
    await expect(page.getByRole("tab", { name: "Settings" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    const html = await page.content();
    expect(html).not.toContain('printerId":"$NaN');
    expect(problems).toEqual([]);
  });

  test("an operator can resolve a stale active job from the queue", async ({ page }) => {
    const problems = await collectPageProblems(page);

    await page.goto("/printers");
    await page.getByRole("tab", { name: "Queue" }).click();
    await page.getByRole("button", { name: "Active", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "Active print jobs" }).getByText("interrupted-part.gcode"),
    ).toBeVisible();
    await page.getByRole("button", { name: "Resolve" }).click();

    const dialog = page.getByRole("dialog", { name: "Resolve stale job" });
    await expect(dialog).toContainText("does not send a command to the printer");
    await dialog.getByRole("button", { name: "Mark failed" }).click();

    await page.getByRole("button", { name: "Recent", exact: true }).click();
    await expect(page.getByRole("region", { name: "Recent print jobs" })).toBeVisible();
    await expect(
      page.getByRole("region", { name: "Recent print jobs" }).getByText(/^failed$/i),
    ).toBeVisible();
    expect(problems).toEqual([]);
  });
});

test.describe("printer workbench", () => {
  test("keeps the active print dashboard visible while sending commands", async ({ page }) => {
    const problems = await collectPageProblems(page);
    const connected = Promise.withResolvers<WebSocketRoute>();
    await page.routeWebSocket(/\/api\/v1\/printers\/3\/ws\?/, (socket) => {
      connected.resolve(socket);
    });

    const heatRequest = Promise.withResolvers<{ heater: string; target: number }>();
    const heatCommands: { heater: string; target: number }[] = [];
    const acceptHeat = Promise.withResolvers<void>();
    await page.route("**/api/v1/printers/3/temperature", async (route) => {
      const command = route.request().postDataJSON();
      heatCommands.push(command);
      heatRequest.resolve(command);
      await acceptHeat.promise;
      await route.fulfill({ json: { ok: true } });
    });
    for (const action of ["tune", "pause", "resume"]) {
      await page.route(`**/api/v1/printers/3/${action}`, (route) =>
        route.fulfill({ json: { ok: true } }),
      );
    }

    await page.goto("/printers/3");
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    const socket = await connected.promise;
    const update = (data: PrinterSnapshot, type = "update") =>
      socket.send(JSON.stringify({ type, data }));
    update(
      {
        webhooks: { state: "ready" },
        print_stats: {
          state: "printing",
          filename: "bracket.gcode",
          print_duration: 120,
          total_duration: 137,
        },
        extruder: { temperature: 204, target: 210 },
        heater_bed: { temperature: 59, target: 60 },
        virtual_sdcard: { progress: 0.42 },
        gcode_move: { speed_factor: 1, extrude_factor: 1 },
        fan: { speed: 0.6 },
      },
      "snapshot",
    );

    const job = page.getByRole("region", { name: "Current job" });
    const thermal = page.getByRole("region", { name: "Temperatures" });
    const graph = thermal.getByRole("figure", { name: "Heater history" });
    const tuning = page.getByRole("region", { name: "Print tuning" });
    await expect(job.getByText("bracket.gcode", { exact: true })).toBeInViewport();
    await expect(job.getByText("Elapsed", { exact: true })).toBeInViewport();
    await expect(job.getByText("2m 17s", { exact: true })).toBeInViewport();
    await expect(job.getByText("Print time", { exact: true })).toBeInViewport();
    await expect(job.getByText("2m 0s", { exact: true })).toBeInViewport();
    await expect(graph).toBeInViewport();
    await expect(graph).toContainText("204 °C");
    await expect(
      tuning.getByRole("spinbutton", { name: "Print speed target (%)" }),
    ).toBeInViewport();
    await expect(page.getByRole("region", { name: "Toolhead" })).toBeInViewport();
    await expect(page.getByRole("tab", { name: "Controls", exact: true })).toHaveCount(0);

    const target = thermal.getByRole("spinbutton", { name: "Hotend target" });
    await target.fill("215");
    update({ extruder: { temperature: 207, target: 211 } });
    await expect(thermal.getByText("Target 211 °C")).toBeVisible();
    await expect(target).toHaveValue("215");
    await expect(target).toBeFocused();

    try {
      await target.press("Enter");
      await expect(thermal.getByText("Sending command…")).toBeVisible();
      expect(await heatRequest.promise).toEqual({ heater: "extruder", target: 215 });
      await expect(job.getByText("bracket.gcode", { exact: true })).toBeInViewport();
      await expect(graph).toBeInViewport();
      await expect(page).toHaveURL(/\/printers\/3$/);
    } finally {
      acceptHeat.resolve();
    }
    await expect(thermal.getByText("Target command sent for 215 °C")).toBeVisible();
    await expect(thermal.getByText("Target 211 °C")).toBeVisible();
    await expect(target).toBeFocused();
    update({ extruder: { temperature: 209, target: 215 }, heater_bed: { temperature: 60 } });
    await expect(thermal.getByText("Target 215 °C", { exact: true })).toBeVisible();

    await tuning.getByRole("spinbutton", { name: "Print speed target (%)" }).fill("115");
    await tuning.getByRole("button", { name: "Set Print speed" }).click();
    await expect(tuning.getByText("Tuning command sent")).toBeVisible();
    await expect(tuning.getByText("100%", { exact: true })).toHaveCount(2);
    update({ gcode_move: { speed_factor: 1.15 } });
    await expect(tuning.getByText("115%", { exact: true })).toBeVisible();

    await job.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(job.getByText("Pause command sent")).toBeVisible();
    await expect(job.getByRole("button", { name: "Resume", exact: true })).toHaveCount(0);
    update({ print_stats: { state: "paused" } });
    await job.getByRole("button", { name: "Resume", exact: true }).click();
    await expect(job.getByText("Resume command sent")).toBeVisible();
    update({ print_stats: { state: "printing" } });
    await expect(job.getByRole("button", { name: "Pause", exact: true })).toBeEnabled();
    await expect(graph).toBeInViewport();
    await expect(page).toHaveURL(/\/printers\/3$/);
    expect(problems).toEqual([]);

    await page.screenshot({ path: test.info().outputPath("klipper-workbench.png") });
    const edges = async (name: string) => {
      const { y, bottom, x, right } = await boxOf(page.getByRole("region", { name, exact: true }));
      return { top: Math.round(y), bottom: Math.round(bottom), left: x, right };
    };
    const [current, toolhead, machine] = await Promise.all(
      ["Current job", "Toolhead", "Machine"].map(edges),
    );
    const [heat, tuned, macros, output] = await Promise.all(
      ["Temperatures", "Print tuning", "Macros", "Console"].map(edges),
    );
    const span = ({ top, bottom }: typeof current) => ({ top, bottom });
    expect([span(toolhead), span(machine)]).toEqual([span(current), span(current)]);
    expect([tuned.top, output.top]).toEqual([heat.top, heat.top]);
    expect([macros.bottom, output.bottom]).toEqual([heat.bottom, heat.bottom]);
    const pause = await boxOf(job.getByRole("button", { name: "Pause", exact: true }));
    const cancel = await boxOf(job.getByRole("button", { name: "Cancel print…" }));
    expect(cancel.x - pause.right).toBeGreaterThan(300);
    update({ print_stats: { state: "standby" } });
    const presets = thermal.getByRole("group", { name: "Material preset" });
    const petg = presets.getByRole("radio", { name: "PETG 240 / 80 °C" });
    await expect(petg).toBeEnabled();
    await petg.click();
    await expect(petg).toBeChecked();
    expect(heatCommands).toEqual([{ heater: "extruder", target: 215 }]);
    await thermal.getByRole("button", { name: "Preheat" }).click();
    await expect
      .poll(() => heatCommands)
      .toEqual([
        { heater: "extruder", target: 215 },
        { heater: "extruder", target: 240 },
        { heater: "bed", target: 80 },
      ]);
    await page.screenshot({ path: test.info().outputPath("klipper-presets.png") });
  });

  test("resolves a legacy Controls bookmark to the Bambu dashboard", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
    const problems = await collectPageProblems(page);
    await page.addInitScript(() =>
      localStorage.setItem("printstash.printer-card.show-image", "true"),
    );
    const sidebar = page.getByRole("button", { name: "Toggle sidebar" });
    await page.route("**/api/v1/printers/3", async (route) => {
      const response = await route.fetch();
      const printer = await response.json();
      await route.fulfill({
        response,
        json: {
          ...printer,
          provider: "bambu_lan",
          model_name: "Bambu Lab P1S",
          capabilities: {
            ...printer.capabilities,
            can_pause: true,
            can_resume: true,
            can_cancel: true,
            can_send_gcode: false,
            can_report_material_state: true,
          },
        },
      });
    });
    await page.route("**/api/v1/printers/3/material-state", (route) =>
      route.fulfill({
        json: {
          tools: [],
          slots: [
            {
              slot_key: "ams:0:0",
              source: "bambu_ams",
              state: "loaded",
              material_type: "PETG",
              color_hex: "#4169E1",
              stale: false,
            },
            ...["loaded", "empty", "unknown"].map((state, index) => ({
              slot_key: `ams:0:${index + 1}`,
              source: "bambu_ams",
              state,
              material_type: state === "loaded" ? "PLA" : null,
              color_hex: state === "loaded" ? "#F2C166" : null,
              stale: false,
            })),
          ],
        },
      }),
    );
    const connected = Promise.withResolvers<WebSocketRoute>();
    await page.routeWebSocket(/\/api\/v1\/printers\/3\/ws\?/, (socket) => {
      connected.resolve(socket);
    });

    await page.goto("/printers/3?tab=controls");
    if ((await sidebar.getAttribute("aria-expanded")) === "true") await sidebar.click();
    await expect(sidebar).toHaveAttribute("aria-expanded", "false");
    const socket = await connected.promise;
    socket.send(
      JSON.stringify({
        type: "snapshot",
        data: {
          print_stats: { state: "standby" },
          extruder: { temperature: 22, target: 0 },
          heater_bed: { temperature: 22, target: 0 },
          fan: { speed: 0 },
        },
      }),
    );
    const job = page.getByRole("region", { name: "Current job" });
    const machine = page.getByRole("region", { name: "Machine" });
    const portrait = machine.locator("img");
    const idle = job.getByText("No active print");
    const queue = job.getByRole("button", { name: "Add to queue", exact: true });
    const history = page.getByRole("region", { name: "Print history" });
    const thermal = page.getByRole("region", { name: "Temperatures" });
    await expect(idle).toBeInViewport();
    await expect(queue).toBeInViewport();
    await expect(portrait).toBeInViewport();
    await expect(
      history.getByText("skadis_kitchen-roll_screw", { exact: true }).first(),
    ).toBeInViewport();
    await expect(history.getByText("Failed", { exact: true })).toBeVisible();
    const fan = thermal.getByRole("region", { name: "Part cooling fan" });
    const graph = thermal.getByRole("figure", { name: "Heater history" });
    const [back, hotendToggle, bedToggle] = await Promise.all([
      page.getByRole("link", { name: "Back", exact: true }).boundingBox(),
      graph.getByRole("button", { name: "Plot Hotend", exact: true }).boundingBox(),
      graph.getByRole("button", { name: "Plot Bed", exact: true }).boundingBox(),
    ]);
    expect(back!.height).toBeGreaterThanOrEqual(24);
    expect(hotendToggle!.height).toBeGreaterThanOrEqual(24);
    expect(bedToggle!.height).toBeGreaterThanOrEqual(24);
    const hotendPlot = graph.getByRole("group", { name: "Hotend" });
    const bedPlot = graph.getByRole("group", { name: "Bed" });
    await expect(fan).toContainText("0%");
    const rotor = fan.locator("svg");
    await expect(rotor).toBeVisible();
    await expect(rotor).toHaveCSS("transition-property", "none");
    await expect(rotor).toHaveCSS("transform", "matrix(1, 0, 0, 1, 0, 0)");
    await expect(thermal.getByText("22 °C", { exact: true })).toHaveCount(2);
    await expect(graph.locator("circle, polyline")).toHaveCount(0);
    const hotendBox = (await hotendPlot.boundingBox())!;
    const bedBox = (await bedPlot.boundingBox())!;
    expect(bedBox.y).toBeGreaterThan(hotendBox.y + hotendBox.height);
    expect(bedBox.x).toBe(hotendBox.x);
    expect(bedBox.width).toBe(hotendBox.width);
    for (const [plot, box] of [
      [hotendPlot, hotendBox],
      [bedPlot, bedBox],
    ] as const) {
      const ticks = plot.locator("span").filter({ hasText: /^(40|20|0) °C$/ });
      await expect(ticks).toHaveCount(3);
      for (const tick of await ticks.all()) {
        const bounds = (await tick.boundingBox())!;
        expect(bounds.y).toBeGreaterThanOrEqual(box.y);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(box.y + box.height);
      }
    }
    socket.send(
      JSON.stringify({
        type: "update",
        data: { extruder: { temperature: 22 }, heater_bed: { temperature: 22 } },
      }),
    );
    await expect(hotendPlot.locator("polyline")).toHaveCount(1);
    await expect(bedPlot.locator("polyline")).toHaveCount(1);
    await expect(graph.locator("circle, [stroke-dasharray]")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Config", exact: true })).toHaveCount(0);
    const machineBox = (await machine.boundingBox())!;
    const jobBox = (await job.boundingBox())!;
    const idleBox = (await idle.boundingBox())!;
    const queueBox = (await queue.boundingBox())!;
    expect(machineBox.y).toBe(jobBox.y);
    expect(machineBox.x + machineBox.width).toBeLessThanOrEqual(jobBox.x);
    expect((await portrait.boundingBox())!.height).toBeGreaterThan(160);
    expect(queueBox.x - (idleBox.x + idleBox.width)).toBeLessThan(32);
    await expect(page.getByRole("region", { name: "AMS A" }).getByRole("listitem")).toHaveCount(4);
    await expect(page.getByRole("region", { name: "AMS A" }).getByText("PETG")).toBeInViewport();
    await page.screenshot({ path: test.info().outputPath("bambu-idle.png") });
    socket.send(
      JSON.stringify({
        type: "update",
        data: {
          print_stats: { state: "printing", filename: "bambu-part.gcode" },
          extruder: { temperature: 220, target: 220 },
          heater_bed: { temperature: 60, target: 60 },
          fan: { speed: 0.5 },
        },
      }),
    );
    await expect(page.getByRole("tab", { name: "Status", exact: true })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(page.getByRole("region", { name: "AMS A" }).getByText("PETG")).toBeInViewport();
    await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeEnabled();
    await expect(job.getByText("bambu-part.gcode", { exact: true })).toBeVisible();
    await expect(job.getByText("Elapsed", { exact: true })).toHaveCount(0);
    await expect(job.getByText("Print time", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("figure", { name: "Heater history" })).toContainText("220 °C");
    await expect(fan).toContainText("50%");
    await expect(rotor).toHaveCSS(
      "transform",
      "matrix(-0.707107, 0.707107, -0.707107, -0.707107, 0, 0)",
    );
    for (const panel of ["Toolhead", "Print tuning", "Bed mesh"]) {
      await expect(page.getByRole("region", { name: panel })).toHaveCount(0);
    }
    await expect(page.getByRole("spinbutton", { name: "Hotend target" })).toHaveCount(0);
    await expect(page).toHaveURL(/\/printers\/3\?tab=controls$/);
    await page.screenshot({ path: test.info().outputPath("bambu-workbench-dark.png") });
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await expect(rotor).toHaveCSS("transition-property", /^transform(?:,|$)/);
    await history.getByRole("link", { name: "Jobs", exact: true }).click();
    await expect(page).toHaveURL(/\?tab=jobs$/);
    await expect(page.getByRole("table", { name: "Print history" })).toContainText(
      "skadis_kitchen-roll_screw",
    );
    expect(problems).toEqual([]);
  });
});

test.describe("fleet maintenance", () => {
  test("records the care a printer needs", async ({ page }) => {
    let done: string[] = [];
    await page.route("**/api/v1/printers", (route) =>
      route.fulfill({
        json: [aPrinter({ id: 3, name: "Voron" }), aPrinter({ id: 4, name: "Prusa" })],
      }),
    );
    await page.route("**/api/v1/fleet/maintenance", (route) =>
      route.fulfill({
        json: aFleetCare({
          printers: [
            printerCares(3, { belts: 200 }),
            printerCares(4, { nozzle: done.includes("nozzle") ? 0 : 420 }),
          ],
        }),
      }),
    );
    await page.route("**/api/v1/fleet/maintenance/services?**", (route) => {
      const items = done.map((category, id) =>
        aMaintenanceLog({ id, printer_id: 4, category, note: "Hardened 0.4" }),
      );
      return route.fulfill({ json: { items, total: items.length } });
    });
    await page.route("**/api/v1/fleet/printers/4/services", (route) => {
      done = route.request().postDataJSON().done;
      return route.fulfill({ status: 201, json: [] });
    });

    await page.goto("/printers?tab=maintenance");
    const needs = page.getByRole("region", { name: "What each printer needs" });
    await expect(needs.getByRole("listitem").first()).toContainText("120 h overdue");
    await needs.getByRole("button", { name: "Log service on Prusa" }).click();
    const dialog = page.getByRole("dialog", { name: "Log service" });
    await expect(dialog.getByRole("checkbox", { name: "Nozzle" })).toBeChecked();
    await dialog.getByRole("textbox", { name: /Service notes/ }).fill("Hardened 0.4");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();

    await expect(dialog).toHaveCount(0);
    await expect(needs.getByRole("listitem").last()).toContainText("in 300 h");
    await expect(page.getByRole("region", { name: "Done" })).toContainText("Hardened 0.4");
  });
});
