/** The printer workspace keeps status, motion and queue controls usable on a phone. */
import { expect, test } from "@playwright/test";
import {
  aPrinter,
  aPrinterDiagnostics,
  aSpool,
  aSpoolmanStatus,
} from "../../src/test-support/factories";
import type { FleetSummary } from "../../src/types";
import { useMockApi } from "./_setup";
import { PIXEL_9, PIXEL_9_LANDSCAPE } from "../playwright-mobile";

useMockApi();

test.use({ viewport: { width: 320, height: 568 } });

test.describe("Pixel 9", () => {
  test.use(PIXEL_9);

  test("labels the phone return with the printer list destination", async ({ page }) => {
    await page.goto("/printers/3");
    await expect(page.getByRole("tab", { name: "Status" })).toBeVisible();
    const toolbar = page.getByRole("banner");
    const back = toolbar.getByRole("link", { name: "Printers", exact: true });
    await expect(back).toHaveText("Printers");
    await back.tap();
    await expect(page).toHaveURL(/\/printers$/);
  });

  test("keeps the printer controls easy to tap", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/printers/3");
    const motion = page.getByRole("region", { name: "Cabezal", exact: true });
    const tuning = page.getByRole("region", { name: "Ajustes de impresión", exact: true });
    const step = motion.getByRole("button", { name: "10 mm", exact: true });
    await step.tap();
    await expect(step).toHaveAttribute("aria-pressed", "true");
    await expect(tuning.getByRole("spinbutton")).toHaveCount(3);
    for (const size of [PIXEL_9.viewport, PIXEL_9_LANDSCAPE, { width: 320, height: 568 }]) {
      await page.setViewportSize(size);
      for (const section of [motion, tuning]) {
        await expect(section).toBeVisible();
        const targets = section.getByRole("button").or(section.getByRole("spinbutton"));
        // The step scales down briefly while pressed. Measure the settled touch targets.
        await expect
          .poll(() =>
            targets.evaluateAll((controls) =>
              controls
                .filter((el) => {
                  const { width, height } = el.getBoundingClientRect();
                  return height < 44 || width < 44;
                })
                .map((el) => el.getAttribute("aria-label") ?? el.textContent),
            ),
          )
          .toEqual([]);
        expect(await section.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(
          1,
        );
      }
      const speed = tuning.getByRole("spinbutton", { name: /Velocidad de impresión/ });
      await speed.scrollIntoViewIfNeeded();
      await expect(speed).toBeInViewport({ ratio: 1 });
    }
  });

  test("keeps the profile tabs in place when the available actions change", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/profiles");
    const filaments = page.getByRole("tab", { name: /^Filamentos/ });
    await expect(filaments).toHaveAttribute("aria-selected", "true");
    const top = () => filaments.evaluate((tab) => tab.getBoundingClientRect().top);
    const start = await top();
    for (const name of [/^Impresoras/, /^Precios/, /^Filamentos/]) {
      const tab = page.getByRole("tab", { name });
      await tab.tap();
      await expect(tab).toHaveAttribute("aria-selected", "true");
      expect(await top()).toBeCloseTo(start, 0);
    }
    const create = page.getByRole("button", { name: "Nuevo perfil de filamento" });
    const sync = page.getByRole("button", { name: "Sincronizar Spoolman" });
    await page.evaluate(() => document.fonts.ready);
    expect((await sync.boundingBox())!.y).toBe((await create.boundingBox())!.y);
    await create.tap();
    await expect(page.getByRole("dialog", { name: "Nuevo perfil de filamento" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(create).toBeFocused();
    await page.setViewportSize({ width: 320, height: 568 });
    for (const action of [sync, create]) {
      const bounds = (await action.boundingBox())!;
      expect(bounds.width).toBeGreaterThanOrEqual(288);
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(320);
    }
  });

  test("navigates the printer tab menu with a keyboard", async ({ page }) => {
    await page.goto("/printers/3");
    const more = page.getByRole("button", { name: "More tabs" });
    await more.press("Enter");
    const menu = page.getByRole("menu", { name: "More tabs" });
    await expect(menu.getByRole("menuitemradio").first()).toBeFocused();
    await page.keyboard.press("End");
    const last = menu.getByRole("menuitemradio").last();
    await expect(last).toBeFocused();
    await page.setViewportSize({ width: 568, height: 320 });
    await expect(last).toBeInViewport({ ratio: 1 });
    await page.keyboard.press("Escape");
    await expect(more).toBeFocused();
    await page.setViewportSize(PIXEL_9.viewport);
    await more.tap();
    await menu.getByRole("menuitemradio", { name: "Jobs" }).tap();
    const jobs = page.getByRole("tab", { name: "Jobs" });
    await expect(jobs).toHaveAttribute("aria-selected", "true");
    await expect(jobs).toBeInViewport({ ratio: 1 });
    await jobs.press("ArrowLeft");
    await expect(page.getByRole("tab", { name: "Files" })).toBeFocused();
  });
});

test.describe("Fleet navigation", () => {
  test("shows German phone diagnostic results without splitting the badge", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "de"));
    await page.route("**/api/v1/printers/3/diagnostics", (route) =>
      route.fulfill({
        json: aPrinterDiagnostics({
          printer_id: 3,
          checks: [{ name: "configuration", ok: true, detail: "OK" }],
        }),
      }),
    );
    await page.goto("/printers/3?tab=diagnostics");
    const row = page.getByRole("row", { name: /Verbindungskonfiguration/ });
    await row.scrollIntoViewIfNeeded();
    await expect(row).toBeInViewport({ ratio: 1 });
    const badge = row.getByText("Bestanden", { exact: true });
    expect(await badge.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    const title = row.getByRole("rowheader");
    expect(await title.evaluate((el) => el.clientWidth)).toBeGreaterThanOrEqual(200);
  });

  test("opens maintenance from the full set of phone fleet tabs", async ({ page }) => {
    await page.goto("/printers");
    const strip = page.getByRole("tablist").filter({ hasText: "Fleet analytics" });
    await expect(strip.getByRole("tab")).toHaveCount(4);
    expect(await strip.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await strip.getByRole("tab", { name: "Maintenance" }).click();
    const nozzle = page
      .getByRole("region", { name: "What each printer needs" })
      .getByText("Nozzle · every 300 print hours", { exact: true });
    await nozzle.scrollIntoViewIfNeeded();
    await expect(nozzle).toBeInViewport({ ratio: 1 });
    expect(
      await page.getByRole("main").evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
  });

  test("fits Spanish routing choices inside the phone queue dialog", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/printers?tab=queue");
    await page.getByRole("button", { name: "Añadir a la cola", exact: true }).first().click();
    const dialog = page.getByRole("dialog", { name: "Añadir a la cola" });
    const routing = dialog.getByRole("group", { name: "Destino", exact: true });
    await routing.scrollIntoViewIfNeeded();
    const label = routing.getByText("Impresora predeterminada", { exact: true });
    expect(
      await label.evaluate((el) => el.clientHeight / parseFloat(getComputedStyle(el).lineHeight)),
    ).toBeLessThan(2.1);
    await routing.getByRole("radio", { name: "Grupo" }).check();
    const group = dialog.getByRole("button", { name: "Grupo de destino" });
    await group.scrollIntoViewIfNeeded();
    await expect(group).toBeInViewport({ ratio: 1 });
    await dialog.getByRole("button", { name: "Cancelar" }).click();
    await expect(dialog).toBeHidden();
  });

  test("keeps dispatch details together when switching from the phone table to the map", async ({
    page,
  }) => {
    const name = "Workshop Neptune 4 Plus";
    const job = "under-desk-storage-box.gcode";
    const summary: FleetSummary = {
      total_printers: 1,
      active_jobs: 1,
      queued_jobs: 0,
      draining_printers: 0,
      maintenance_printers: 0,
      attention_jobs: 0,
      printers: [
        {
          printer_id: 3,
          name,
          status: "printing",
          progress: 0.62,
          group: "Workshop",
          loaded_slots: [],
          nozzle_diameter_mm: 0.4,
          current_job_id: 156,
          current_job_name: job,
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
    };
    await page.route("**/api/v1/fleet/summary", (route) => route.fulfill({ json: summary }));
    await page.goto("/printers?tab=queue");
    const routing = page.getByRole("region", { name: "Farm routing" });
    const table = routing.getByRole("table", { name: "Farm dispatch" });
    await expect(routing.getByRole("button", { name: "Table", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    const row = table.getByRole("row", { name: new RegExp(name) });
    await row.scrollIntoViewIfNeeded();
    const printer = row.getByRole("button", { name, exact: true });
    expect(await printer.evaluate((el) => el.clientWidth)).toBeGreaterThan(150);
    await expect(row.getByText(job, { exact: true })).toBeVisible();
    await expect(row.getByRole("progressbar")).toHaveAttribute("value", "62");
    // Fractional grid rows round to whole pixels when scrolled into view.
    await expect(row).toBeInViewport({ ratio: 0.999 });
    expect(await row.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const map = routing.getByRole("button", { name: "Map", exact: true });
    expect((await map.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await map.click();
    const fit = routing.getByRole("button", { name: "Fit map" });
    const destination = routing.locator('[data-id="printer-3"]').getByRole("button", { name });
    await expect(destination).toBeVisible();
    const label = destination.getByText(name, { exact: true });
    const typeSize = () =>
      label.evaluate(
        (el: HTMLElement) =>
          (parseFloat(getComputedStyle(el).fontSize) * el.getBoundingClientRect().width) /
          el.offsetWidth,
      );
    await expect.poll(typeSize).toBeGreaterThanOrEqual(13);
    await routing.getByRole("button", { name: "Zoom in" }).click();
    await expect.poll(typeSize).toBeGreaterThan(16);
    await fit.click();
    await expect.poll(typeSize).toBeLessThan(16);
    await destination.click();
    const inspector = routing.getByRole("complementary", { name: "Route inspector" });
    await expect(inspector.getByRole("heading", { name })).toBeInViewport();
    await inspector.getByRole("button", { name: "Farm dispatcher" }).click();
    await expect(destination).toBeFocused();
    await expect(destination).toBeInViewport({ ratio: 1 });
    await destination.click();
    await inspector.getByRole("button", { name: "Filter jobs" }).click();
    const queue = page.getByRole("heading", { name: "Print queue", exact: true });
    await expect(queue).toBeFocused();
    await expect(queue).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: "Active", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await page.setViewportSize({ width: 768, height: 1024 });
    await expect.poll(typeSize).toBeGreaterThanOrEqual(13);
    expect(await routing.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await page.setViewportSize({ width: 1024, height: 768 });
    const splitMap = routing.locator('[data-layout="split"] .routing-scroll');
    await expect(splitMap).toBeVisible();
    await expect.poll(() => splitMap.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
    await routing.getByRole("button", { name: "Table", exact: true }).click();
    await expect(row).toBeVisible();
  });

  test("opens recent jobs from a German phone queue", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "de"));
    await page.goto("/printers?tab=queue");
    const scopes = page.getByRole("group", { name: "Warteschlangenansicht" });
    const recent = scopes.getByRole("button", { name: "Kürzlich beendet" });
    await expect(scopes.getByRole("button")).toHaveCount(3);
    expect(await scopes.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(
      320,
    );
    await recent.scrollIntoViewIfNeeded();
    await expect(recent).toBeInViewport({ ratio: 1 });
    await recent.click();
    await expect(recent).toHaveAttribute("aria-pressed", "true");
  });

  test("returns focus to the model picker inside the queue dialog", async ({ page }) => {
    await page.goto("/printers?tab=queue");
    await page.getByRole("button", { name: "Add to queue", exact: true }).first().click();
    const dialog = page.getByRole("dialog", { name: "Add to queue" });
    const trigger = dialog.getByRole("button", { name: "Model", exact: true });
    await trigger.click();
    const picker = page.getByRole("dialog", { name: "Model", exact: true });
    await expect(picker.getByPlaceholder("Search models")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(picker).toBeHidden();
    await expect(trigger).toBeFocused();
    await expect(dialog).toBeVisible();
  });

  test("reveals the selected printer tab on a narrow deep link", async ({ page }) => {
    await page.goto("/printers/3?tab=settings");
    await expect(page.getByRole("tab", { name: "Settings", selected: true })).toBeInViewport({
      ratio: 1,
    });
  });

  test("contains printer scrolling above the bottom navigation", async ({ page }) => {
    await page.goto("/printers/3");
    await expect(page.getByRole("tab", { name: "Status" })).toBeVisible();
    const last = page.getByRole("main").getByRole("button").last();
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await expect(page.getByRole("navigation", { name: "Navigation" })).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
  });
});

test.describe("Materials and profiles", () => {
  test("fits all three Spanish profile tabs on a phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/profiles");
    const strip = page.getByRole("tablist").filter({ hasText: "Precios" });
    await expect(strip.getByRole("tab")).toHaveCount(3);
    await page.evaluate(() => document.fonts.ready);
    expect(await strip.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    const pricing = strip.getByRole("tab", { name: "Precios" });
    await pricing.click();
    await expect(pricing).toHaveAttribute("aria-selected", "true");
    await expect(strip.getByRole("tab").first()).toBeInViewport({ ratio: 1 });
  });

  test("fits each spool's details in the phone inventory", async ({ page }) => {
    await page.route("**/api/v1/spoolman", (route) => route.fulfill({ json: aSpoolmanStatus() }));
    await page.route("**/api/v1/spoolman/spools*", (route) =>
      route.fulfill({ json: [aSpool({ location: "Workshop shelf" })] }),
    );
    await page.goto("/materials");
    const spool = page.getByRole("row", { name: /PLA Red/ });
    await expect(spool).toBeVisible();
    expect(await spool.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(320);
    await expect(spool.getByText("Workshop shelf")).toBeVisible();
    await expect(spool.getByText("Manufacturer")).toBeVisible();
  });

  for (const width of [320, 820]) {
    test(`keeps Profiles actions in the workspace at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/profiles");
      const action = page.getByRole("button", { name: "New filament preset" });
      await expect(action).toBeInViewport({ ratio: 1 });
      const heading = page.getByRole("heading", { name: "Profiles", exact: true });
      expect(await heading.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await action.click();
      await expect(page.getByRole("dialog")).toBeInViewport();
    });
  }

  test("reveals the requested preset below a long phone list", async ({ page }) => {
    await page.route("**/api/v1/filament-profiles", async (route) => {
      const response = await route.fetch();
      const [base] = await response.json();
      await route.fulfill({
        json: Array.from({ length: 12 }, (_, i) => ({
          ...base,
          id: i + 1,
          name: "Preset " + String(i + 1).padStart(2, "0"),
        })),
      });
    });
    await page.goto("/profiles");
    await page.getByRole("button", { name: /^Preset 02/ }).click();
    await expect(page.getByRole("heading", { name: "Preset 02" })).toBeInViewport({ ratio: 1 });
  });
});

test.describe("Touch fleet", () => {
  test.use(PIXEL_9);

  test("fits Spanish labels beside live printer readings", async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem("printstash.locale", "es");
      localStorage.setItem("ps-sidebar-width", "520");
    });
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        json: {
          ...(await response.json()),
          printers: [
            {
              printer_id: 3,
              name: "Workshop",
              status: "printing",
              current_job_id: 1,
              current_job_name: "storage-bin.gcode",
              progress: 0.62,
              telemetry: { nozzle_c: 210, bed_c: 60, part_fan_speed: 1 },
              loaded_slots: [],
            },
          ],
        },
      });
    });
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/printers");
    const card = page.getByRole("article").filter({ hasText: "storage-bin.gcode" });
    await expect(card.getByText("62%", { exact: true })).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    for (const width of [768, 1024, 412, 320]) {
      await page.setViewportSize({ width, height: 1024 });
      for (const name of ["Trabajo actual", "Ventilador"]) {
        const label = card.getByText(name, { exact: true });
        await expect(label).toBeVisible();
        expect(await label.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(
          1,
        );
      }
    }
  });
});

test.describe("Printer details", () => {
  test("fits the Spanish Spoolman action below the phone explanation", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.goto("/printers/3?tab=materials");
    const heading = page.getByRole("heading", { name: "Consumo en Spoolman" });
    const action = page.getByRole("button", { name: "Comprobar quién registra el consumo" });
    await action.scrollIntoViewIfNeeded();
    await expect(action).toBeInViewport({ ratio: 0.99 });
    await expect(heading).toBeVisible();
    expect(await heading.evaluate((el) => el.clientWidth)).toBeGreaterThan(160);
  });

  test("shows the full idle printer message on a Spanish phone", async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("printstash.locale", "es"));
    await page.route("**/api/v1/fleet/summary", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        json: {
          ...(await response.json()),
          printers: [
            {
              printer_id: 3,
              name: "Workshop",
              status: "idle",
              current_job_id: null,
              current_job_name: null,
              loaded_slots: [],
            },
          ],
        },
      });
    });
    await page.goto("/printers");
    const idle = page.getByText("No hay ninguna impresión activa", { exact: true });
    await expect(idle).toBeVisible();
    expect(await idle.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    expect(await idle.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
  });

  for (const [tab, list, inspector] of [
    ["jobs", "Print history", "Selected run"],
    ["files", "Printer files", "Selected file"],
  ] as const) {
    test(`returns to the selected row from a long phone list of ${tab}`, async ({ page }) => {
      await page.setViewportSize({ width: 412, height: 923 });
      await page.route(`**/api/v1/printers/3/${tab}*`, async (route) => {
        const response = await route.fetch();
        const [record] = await response.json();
        await route.fulfill({
          json: Array.from({ length: 20 }, (_, i) => ({
            ...record,
            id: i + 1,
            display_name: `part-${i}.gcode`,
            remote_filename: `part-${i}.gcode`,
            original_filename: `part-${i}.gcode`,
          })),
        });
      });
      await page.goto(`/printers/3?tab=${tab}`);
      const table = page.getByRole("table", { name: list });
      const row = table.getByRole("row").nth(3).getByRole("button").first();
      await row.click();
      await expect(row).toHaveAttribute("aria-pressed", "true");
      const details = page.getByRole("complementary", { name: inspector });
      const back = details.getByRole("button", { name: list, exact: true });
      const heading = details.getByRole("heading", { name: inspector });
      await expect(heading).toBeInViewport();
      await expect(heading).toBeFocused();
      await page.setViewportSize({ width: 923, height: 412 });
      await expect(back).toBeInViewport({ ratio: 1 });
      await expect(heading).toBeInViewport({ ratio: 1 });
      await expect(heading).toBeFocused();
      await page.keyboard.press("Shift+Tab");
      await expect(back).toBeFocused();
      await page.setViewportSize({ width: 320, height: 568 });
      await expect(back).toBeInViewport({ ratio: 1 });
      await page.keyboard.press("Enter");
      await expect(row).toBeInViewport({ ratio: 1 });
      await expect(row).toBeFocused();
    });
  }

  test("identifies each printer beside its status on a phone", async ({ page }) => {
    const name = "Workshop Sovol SV08";
    await page.route("**/api/v1/printers", (route) =>
      route.fulfill({ json: [aPrinter({ name, group: "Workshop printers" })] }),
    );
    await page.goto("/printers");
    const heading = page.getByRole("heading", { name, exact: true });
    await expect(heading).toBeVisible();
    expect(await heading.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await expect(
      page
        .getByText(/Workshop printers/)
        .filter({ visible: true })
        .last(),
    ).toBeVisible();
    await heading.getByRole("link").click();
    await expect(page).toHaveURL(/\/printers\/\d+/);
  });

  test("keeps print names readable in phone history", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/printers/3?tab=jobs");
    const table = page.getByRole("table", { name: "Print history" });
    const print = table.getByRole("row").nth(1).getByRole("button").first();
    await expect(print).toBeVisible();
    expect(await print.evaluate((el) => el.clientWidth)).toBeGreaterThan(120);
    expect(await table.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(390);
  });
});
