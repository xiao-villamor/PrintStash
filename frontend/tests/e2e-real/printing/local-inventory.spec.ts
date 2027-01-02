/** A workshop without Spoolman can weigh a roll and trace its balance after reloading. */
import { drain, enqueue, importPlate, openWorkshop, trackSpools, read, job } from "./workshop";
import type { Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { expect, SOURCE_ADMIN, test } from "../installations/fixtures";
import { collapseNavigationSidebar, uploadGcodeModel, openModelPage } from "../util";

async function attachReader(page: Page, frame: string) {
  await page.addInitScript((message: string) => {
    Object.defineProperty(navigator, "serial", {
      configurable: true,
      value: {
        requestPort: async () => ({
          open: async () => {},
          readable: new ReadableStream({
            start(controller) {
              controller.enqueue(new TextEncoder().encode(`${message}\r\n`));
            },
          }),
          close: async () => {
            document.body.dataset.reader = "closed";
          },
        }),
      },
    });
  }, frame);
}

async function manageStock(page: Page, name: string) {
  await page.getByRole("button", { name: "Manage", exact: true }).click();
  await page.getByRole("menuitem", { name, exact: true }).click();
}

test.describe("Local inventory", () => {
  test("a live migration rejects consumption after preview", async ({ site }) => {
    const shop = await openWorkshop(site, []);
    await trackSpools(shop);
    const { page, installation } = shop;
    await page.goto("/materials");
    await page.getByRole("button", { name: "Preview migration" }).click();
    const dialog = page.getByRole("dialog", { name: "Preview migration" });
    const load = dialog.getByRole("button", { name: "Read from Spoolman" });
    await load.click();
    await expect(dialog).toContainText("Connected server");
    const use = await page.request.put(`${installation.emulator}/spoolman/api/v1/spool/1/use`, {
      data: { use_weight: 125 },
    });
    expect(use.ok()).toBeTruthy();
    const consent = dialog.getByRole("checkbox");
    const commit = dialog.getByRole("button", { name: "Switch to local inventory" });
    await expect(consent).toHaveCSS("width", "24px");
    await expect(consent).toHaveCSS("height", "24px");
    await consent.click();
    await expect(consent).toBeChecked();
    await commit.click();
    await expect(dialog).toContainText("The inventory or assignments changed");
    await load.click();
    await expect(dialog).toContainText("875 g");
    await expect(commit).toBeDisabled();
    await consent.click();
    await commit.click();
    await expect(dialog).toBeHidden();
    await page.reload();
    await expect(page.getByRole("row", { name: /Mock PLA Black/ })).toContainText(/875\s*g/);
  });

  test("a connected workshop switches verified manual feeds to local rolls", async ({ site }) => {
    const shop = await openWorkshop(site, []);
    await trackSpools(shop);
    const { page, printer } = shop;
    const [roll] = await read<{ id: number; filament_id: number; selection_target: string }[]>(
      page,
      "spoolman/spools",
    );
    const saved = await page.request.put(`/api/v1/printers/${printer.id}/material-state/manual`, {
      data: {
        slots: [
          {
            slot_key: "slot0",
            label: "Rear holder",
            state: "loaded",
            material_type: "PLA",
            spool_id: roll.id,
            spool_filament_id: roll.filament_id,
            spool_selection_target: roll.selection_target,
          },
        ],
      },
    });
    expect(saved.ok(), await saved.text()).toBeTruthy();
    await drain(shop, true);
    const plate = await importPlate(page, "queued-transfer", 10);
    const queued = await enqueue(shop, plate, {
      spool_id: roll.id,
      spool_selection_target: roll.selection_target,
    });
    await page.goto("/materials");
    await page.getByRole("button", { name: "Preview migration" }).click();
    const dialog = page.getByRole("dialog", { name: "Preview migration" });
    await dialog.getByLabel("Spoolman JSON file").setInputFiles({
      name: "spools.json",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify([
          {
            id: roll.id + 1000,
            archived: false,
            filament: { id: 99, name: "Other", material: "PLA", weight: 1000 },
            remaining_weight: 700,
          },
          {
            id: roll.id,
            archived: false,
            filament: {
              id: roll.filament_id,
              name: "Verified blue",
              material: "PLA",
              weight: 1000,
            },
            remaining_weight: 330,
          },
        ]),
      ),
    });
    const commit = dialog.getByRole("button", { name: "Switch to local inventory" });
    await expect(commit).toBeDisabled();
    await dialog.getByRole("checkbox").click();
    await expect(commit).toBeEnabled();
    await expect(dialog).toContainText(`Print #${queued.id}`);
    await commit.click();
    await expect(page.getByRole("row", { name: /Verified blue/ })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("row", { name: /Verified blue/ })).toContainText(/330\s*g/);
    const material = await read<{
      slots: { slot_key: string; spool_id: number; spool_name: string }[];
    }>(page, `printers/${printer.id}/material-state`);
    const feed = material.slots.find((row) => row.slot_key === "slot0");
    expect(feed?.spool_name).toBe("Verified blue");
    expect(feed?.spool_id).not.toBe(roll.id);
    const base = "spoolman/reservations/queue";
    const review = await read<{
      jobs: { etag: string; held: boolean; planned: { spool_id: number }[] }[];
    }>(page, `${base}?job_id=${queued.id}`);
    const [transferred] = review.jobs;
    expect(transferred.held).toBe(true);
    expect(transferred.planned).toMatchObject([
      { spool_id: feed?.spool_id, spool_filament_id: null },
    ]);
    const released = await page.request.post(`/api/v1/${base}/${queued.id}/decision`, {
      headers: { "If-Match": transferred.etag },
      data: { action: "release" },
    });
    expect(released.ok(), await released.text()).toBeTruthy();
    expect((await released.json()).held).toBe(false);
    expect(await read(page, "spoolman")).toMatchObject({
      enabled: false,
      local_inventory: true,
      write_enabled: false,
    });
  });

  test("a connected workshop can check saved feeds without changing inventory", async ({
    site,
  }) => {
    const shop = await openWorkshop(site, []);
    await trackSpools(shop);
    const { page, printer } = shop;
    const [roll] = await read<{ id: number; selection_target: string }[]>(page, "spoolman/spools");
    const saved = await page.request.put(`/api/v1/printers/${printer.id}/material-state/manual`, {
      data: {
        slots: [
          {
            slot_key: "slot0",
            label: "Rear holder",
            state: "loaded",
            material_type: "PLA",
            spool_id: roll.id,
            spool_selection_target: roll.selection_target,
          },
        ],
      },
    });
    expect(saved.ok(), await saved.text()).toBeTruthy();
    await drain(shop, true);
    const plate = await importPlate(page, "migration-check", 10);
    const queued = await enqueue(shop, plate, {
      spool_id: roll.id,
      spool_selection_target: roll.selection_target,
    });
    await page.goto("/materials");
    await page.getByRole("button", { name: "Preview migration" }).click();
    const dialog = page.getByRole("dialog", { name: "Preview migration" });
    await dialog.getByLabel("Spoolman JSON file").setInputFiles({
      name: "spools.json",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify([
          {
            id: roll.id + 1000,
            archived: false,
            filament: { material: "PLA", weight: 1000 },
            remaining_weight: 330,
          },
        ]),
      ),
    });
    await expect(dialog).toContainText("Rear holder");
    await expect(dialog.getByText("Missing from inventory")).toHaveCount(2);
    await expect(dialog).toContainText(`Print #${queued.id} · Spool #${roll.id}`);
    await expect(dialog.getByRole("button", { name: /Import/ })).toHaveCount(0);
    await expect(dialog).toContainText("330 g of active stock");
    await page.keyboard.press("Escape");
    await page.reload();
    await expect(page.getByRole("button", { name: "Preview migration" })).toBeVisible();
    expect((await job(shop, queued.id)).state).toBe("queued");
    expect(await read(page, "inventory")).toEqual({ source: "spoolman", spools: [] });
  });

  test("a standalone field supplies a type before any stock exists", async ({ site }) => {
    const installation = await site.install("fields", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    await page.goto("/materials");
    const dialog = page.getByRole("dialog");
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    const trigger = page.getByRole("button", { name: "Manage", exact: true });
    await trigger.click();
    await expect(page.getByRole("menuitem", { name: "Manufacturers" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(dialog.getByLabel("Field name")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await manageStock(page, "Custom fields");
    await dialog.getByLabel("Field name").fill("Cycles");
    await dialog.getByLabel("Field type").selectOption("number");
    await save.click();
    await expect(dialog).toHaveCount(0);
    await page.reload();
    await manageStock(page, "Manufacturers");
    await dialog.getByLabel("Name", { exact: true }).fill("Workshop");
    await dialog.getByLabel("Reuse field").selectOption({ label: "Cycles · Number" });
    await expect(dialog.getByLabel("Field type")).toHaveValue("number");
    await dialog.getByLabel("Value").fill("12");
    await save.click();
    await expect(dialog).toHaveCount(0);
    await manageStock(page, "Custom fields");
    const remove = dialog.getByRole("button", { name: "Remove field Cycles" });
    await expect(remove).toBeVisible();
    await remove.click();
    await expect(remove).toHaveCount(0);
    const stock = await (await page.request.get("/api/v1/inventory")).json();
    expect(stock.source).toBe("unconfigured");
    expect(stock.field_definitions).toBeUndefined();
    expect(stock.manufacturers[0].custom_fields.extra.Cycles).toBe("12");
  });

  test("a weighed roll retains its movement history after reload", async ({ site }) => {
    const installation = await site.install("materials", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    const preset = await page.request.post("/api/v1/filament-profiles", {
      data: { name: "Ocean PLA", material_type: "PLA", cost_per_kg: 20 },
    });
    expect(preset.ok(), await preset.text()).toBeTruthy();
    const dialog = page.getByRole("dialog");
    const roll = page.getByRole("row", { name: /Ocean PLA/ });
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    await test.step("Set shared filament properties", async () => {
      await page.goto("/profiles?tab=filaments");
      await page.getByRole("button", { name: "Filament properties" }).click();
      await dialog.getByLabel("Diameter (mm)").fill("2");
      await dialog.getByLabel("Density (g/cm³)").fill("1.25");
      await dialog.getByRole("button", { name: "Add custom field" }).click();
      await dialog.getByLabel("Field name").fill("Finish");
      await dialog.getByLabel("Value").fill("Matte");
      await save.click();
      await expect(dialog).toHaveCount(0);
    });
    const externalReads: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/v1/spoolman")) externalReads.push(path);
    });
    await page.goto("/materials");
    await test.step("Save a manufacturer without activating local stock", async () => {
      await manageStock(page, "Manufacturers");
      await dialog.getByLabel("Name", { exact: true }).fill("Workshop");
      await dialog.getByLabel("Tare (g)").fill("200");
      await dialog.getByRole("button", { name: "Add custom field" }).click();
      await dialog.getByLabel("Field name").fill("Cycles");
      await dialog.getByLabel("Field type").selectOption("number");
      await dialog.getByLabel("Value").fill("12");
      await save.click();
      await expect(dialog).toHaveCount(0);
      await page.reload();
    });
    await test.step("Register the roll", async () => {
      await expect(page.getByText(/can’t switch to Spoolman later/)).toBeVisible();
      await page.getByRole("button", { name: "Add spool" }).click();
      await dialog.getByLabel("Filament profile").selectOption({ label: "Ocean PLA" });
      await expect(dialog.getByLabel("Material", { exact: true })).toHaveValue("PLA");
      await dialog.getByLabel("Starting weight (g)").fill("1000");
      await dialog.getByLabel("Remaining weight (g)").fill("1000");
      await dialog.getByLabel("Saved manufacturer").selectOption({ label: "Workshop" });
      await expect(dialog.getByLabel("Tare (g)")).toHaveValue("200");
      await dialog.getByText("Filament and purchase details").click();
      await expect(dialog.getByLabel("Diameter (mm)")).toHaveValue("2");
      await expect(dialog.getByLabel("Density (g/cm³)")).toHaveValue("1.25");
      await expect(dialog.getByLabel("Purchase price")).toHaveValue("20");
      await dialog.getByLabel("Lot number").fill("OC-42");
      await dialog.getByLabel("Reuse field").selectOption({ label: "Finish · Text" });
      await expect(dialog.getByLabel("Value")).toHaveValue("");
      await dialog.getByLabel("Value").fill("Silk");
      await dialog.getByLabel("Reuse field").selectOption({ label: "Cycles · Number" });
      await expect(dialog.getByLabel("Field name").last()).toHaveValue("Cycles");
      await expect(dialog.getByLabel("Field type").last()).toHaveValue("number");
      await expect(dialog.getByLabel("Value").last()).toHaveValue("");
      await dialog.getByLabel("Value").last().fill("4");
      await save.click();
      await expect(roll).toBeVisible();
    });
    await test.step("Weigh the loaded spool", async () => {
      await page.getByRole("button", { name: "Weigh" }).click();
      await dialog.getByLabel("Gross weight (g)").fill("825");
      await dialog.getByLabel("Reason").fill("After the enclosure print");
      await save.click();
      await expect(roll.getByText(/625\s*g/)).toBeVisible();
    });
    await test.step("Read the saved weight and its explanation", async () => {
      await page.reload();
      await expect(roll).toBeVisible();
      await expect(roll.getByText(/625\s*g/)).toBeVisible();
      const stock = await (await page.request.get("/api/v1/inventory")).json();
      expect(stock.manufacturers[0].custom_fields.extra.Cycles).toBe("12");
      expect(stock.spools[0].specifications.extra.Cycles).toBe("4");
      await expect(roll).toContainText(/159.16\s*m/);
      await page.getByRole("button", { name: "History" }).click();
      await expect(dialog).toContainText("After the enclosure print");
      await expect(dialog).toContainText(/375\s*g/);
      expect(externalReads).toEqual([]);
    });
    await test.step("Change the profile without altering the registered roll", async () => {
      await page.goto("/profiles?tab=filaments");
      await page.getByRole("button", { name: "Filament properties" }).click();
      await expect(dialog.getByLabel("Value")).toHaveValue("Matte");
      await dialog.getByLabel("Diameter (mm)").fill("1.75");
      await save.click();
      await expect(dialog).toHaveCount(0);
      await page.goto("/materials");
      await expect(roll).toContainText(/159.16\s*m/);
      const stock = await (await page.request.get("/api/v1/inventory")).json();
      expect(stock.spools[0].specifications.diameter_mm).toBe(2);
      expect(stock.spools[0].specifications.extra.Finish).toBe("Silk");
    });
    await test.step("Identify the original after registering another roll", async () => {
      const more = roll.getByRole("button", { name: /More actions/ });
      await more.click();
      await page.getByRole("menuitem", { name: "Duplicate" }).click();
      await dialog.getByLabel("Name", { exact: true }).fill("Second PLA");
      await dialog.getByLabel("Storage location").fill("Dry box");
      await save.click();
      await expect(page.getByRole("row", { name: /Second PLA/ })).toBeVisible();
      await page.getByRole("combobox", { name: "Group by" }).selectOption("material");
      await expect(page.getByRole("rowheader", { name: /^PLA 2/ })).toContainText(/1,?625\s*g/);
      const location = page.getByRole("combobox", { name: "Storage location" });
      await location.selectOption("Dry box");
      await expect(roll).toHaveCount(0);
      const download = page.waitForEvent("download");
      await manageStock(page, "Export CSV");
      const csv = await readFile(await (await download).path(), "utf8");
      expect(csv).toContain("OC-42");
      expect(csv).toContain("Silk");
      expect(csv).toContain('""Cycles"":""number""');
      expect(csv).toContain("Workshop");
      expect(csv).toContain("Second PLA");
      expect(csv).toContain("Ocean PLA");
      await location.selectOption("");
      await more.click();
      await page.getByRole("menuitem", { name: "Print label" }).click();
      await expect(dialog.getByRole("img", { name: "Print label" })).toBeVisible();
      await dialog.getByRole("radio", { name: "50 × 25 mm" }).click();
      await dialog.getByLabel("Copies").selectOption("2");
      await dialog.getByRole("checkbox", { name: "Starting weight (g)" }).click();
      await expect(dialog).toContainText(/1,?000\s*g/);
      await page.emulateMedia({ media: "print" });
      await expect(page.locator(".spool-print-sheet .spool-label")).toHaveCount(2);
      await expect(page.locator(".spool-print-sheet .spool-label").first()).toHaveAttribute(
        "data-size",
        "compact",
      );
      await expect(page.getByRole("main")).toBeHidden();
      await expect(page.locator(".spool-print-sheet")).toBeVisible();
      await expect(page.locator(".spool-print-sheet")).toContainText("Ocean PLA");
      await page.emulateMedia({ media: "screen" });
      await dialog.getByRole("link", { name: "Open spool" }).click();
      await expect(page.getByRole("link", { name: "All spools" })).toBeVisible();
      await expect(roll).toContainText(/625\s*g/);
      await expect(page.getByText("Second PLA")).toHaveCount(0);
    });
    await test.step("Show the same roll on Home", async () => {
      const { id } = await (await page.request.get("/api/v1/auth/me")).json();
      await page.goto(`/home?layout=spools-0-0-3-3&account=${id}`);
      await page.getByRole("dialog").getByRole("button", { name: "Preview" }).click();
      await page.getByRole("button", { name: "Done", exact: true }).click();
      const shelf = page.getByRole("region", { name: "Spools" });
      await expect(shelf).toContainText("Ocean PLA");
      await expect(shelf).toContainText(/625\s*g/);
    });
    await test.step("Record actual usage on an unlisted printer", async () => {
      const result = page.getByRole("dialog", { name: "Record result" });
      await uploadGcodeModel(page, "Ocean bracket");
      await openModelPage(page, "Ocean bracket");
      await page.getByRole("button", { name: "Record result", exact: true }).click();
      await result.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("button", { name: "Other (not listed)…", exact: true }).click();
      await result.getByLabel("Printer name").fill("Workshop printer");
      await result.getByRole("button", { name: "Spool", exact: true }).click();
      await page.getByRole("option", { name: /Ocean PLA/ }).click();
      await result.getByLabel("Filament used (g)").fill("25");
      await expect(result).toContainText(/After saving, 600\s*g/);
      await result.getByRole("button", { name: "Save record" }).click();
      await expect(result).toBeHidden();
      await page.goto("/materials");
      await expect(roll).toContainText(/600\s*g/);
      await roll.getByRole("button", { name: "History" }).click();
      await expect(dialog).toContainText(/Print #\d+/);
    });
  });

  test("a database product starts an independent roll", async ({ site }) => {
    const installation = await site.install("catalog", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    await page.goto("/materials");
    await page.getByRole("button", { name: "Spool database" }).click();
    const browser = page.getByRole("dialog", { name: "Spool database" });
    await browser.getByRole("searchbox").fill("Prusament Galaxy");
    const option = browser.getByRole("button", {
      name: /Prusament · Prusa Galaxy Black PLA · 1[.]75 mm.*1,?000 g/,
    });
    await expect(option).toBeVisible();
    await option.click();
    const dialog = page.getByRole("dialog", { name: "Add spool" });
    await expect(dialog.getByLabel("Tare (g)")).toHaveValue("193");
    await expect(dialog.getByLabel("Starting weight (g)")).toHaveValue("1000");
    await dialog.getByLabel("Remaining weight (g)").fill("400");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    const row = page.getByRole("row", { name: /Prusa Galaxy Black/ });
    await expect(row).toBeVisible();
    await page.reload();
    await expect(row).toContainText(/400\s*g/);
    const inventory = await (await page.request.get("/api/v1/inventory")).json();
    expect(inventory.spools).toMatchObject([
      {
        vendor: "Prusament",
        material: "PLA",
        color_hex: "3D3E3C",
        specifications: {
          product_id: "prusament_pla_prusagalaxyblack_1000_175_p",
          diameter_mm: 1.75,
          density_g_cm3: 1.24,
        },
      },
    ]);
    await test.step("Scan the saved spool over USB", async () => {
      const ref = inventory.spools[0].label_ref;
      await attachReader(page, `PS1 ${ref}`);
      await page.reload();
      await page.getByRole("button", { name: "Scan NFC" }).click();
      await expect(page).toHaveURL(new RegExp(`/materials[?]roll=${ref}$`));
      await expect(page.locator("body")).toHaveAttribute("data-reader", "closed");
      await expect(page.getByRole("link", { name: "All spools" })).toBeVisible();
      await expect(row).toContainText(/400\s*g/);
    });
  });

  test("a Spoolman snapshot can be retried without duplicating rolls", async ({ site }) => {
    const installation = await site.install("snapshot", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    await page.goto("/materials");
    const dialog = page.getByRole("dialog", { name: "Import from Spoolman" });
    const roll = page.getByRole("row", { name: /Coral PETG/ });
    const snapshot = [
      {
        id: 17,
        archived: false,
        filament: {
          name: "Coral PETG",
          vendor: { name: "Example" },
          material: "PETG",
          weight: 750,
          color_hex: "E7726E",
          density: 1.27,
          diameter: 1.75,
        },
        remaining_weight: 325,
        extra: { nfc_uid: JSON.stringify("04:00:01:AA:0B:FF:55") },
      },
    ];
    for (let attempt = 0; attempt < 2; attempt++) {
      if (attempt === 0) await page.getByRole("button", { name: "Import from Spoolman" }).click();
      else await manageStock(page, "Import from Spoolman");
      await dialog.getByLabel("Spoolman JSON file").setInputFiles({
        name: "spools.json",
        mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify(snapshot)),
      });
      await expect(dialog.getByRole("status")).toContainText(
        attempt === 0 ? "Active stock added: 325 g" : "Already imported: 1",
      );
      if (attempt === 0)
        await expect(dialog.getByRole("status")).toContainText(
          "NFC tags to verify after import: 1",
        );
      expect((await (await page.request.get("/api/v1/inventory")).json()).spools).toHaveLength(
        attempt,
      );
      await dialog.getByRole("button", { name: "Import (1)" }).click();
      await expect(dialog).toBeHidden();
      await expect(roll).toHaveCount(1);
      await page.reload();
      await expect(roll).toContainText(/325\s*g/);
    }
    await roll.getByRole("button", { name: "History" }).click();
    await expect(page.getByRole("dialog")).toContainText("Spoolman #17");
    await page.keyboard.press("Escape");
    await attachReader(page, "PS2 040001aa0bff55");
    await page.reload();
    await roll.getByRole("button", { name: /More actions/ }).click();
    await page.getByRole("menuitem", { name: "Edit", exact: true }).click();
    const editor = page.getByRole("dialog", { name: "Edit spool" });
    await editor.getByRole("button", { name: "Discard suggestion" }).click();
    await expect(editor).toContainText("Save to discard the imported tag suggestion.");
    await editor.getByRole("button", { name: "Undo discard" }).click();
    await editor.getByRole("button", { name: "Verify NFC tag" }).click();
    await expect(editor).toContainText("Tag matches. Save to pair.");
    await expect(editor).toContainText("040001aa0bff55");
    await editor.getByRole("button", { name: "Save", exact: true }).click();
    await expect(editor).toBeHidden();
    await page.reload();
    await page.getByRole("button", { name: "Scan NFC" }).click();
    await expect(page).toHaveURL(/materials[?]roll=[a-f0-9]{32}$/);
    await expect(roll).toContainText(/325\s*g/);
  });

  test("an inventory open in another tab follows committed measurements", async ({ site }) => {
    const installation = await site.install("live", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await collapseNavigationSidebar(page);
    await page.goto("/materials");
    await expect(page.getByRole("button", { name: "Add spool" })).toBeVisible();
    const created = await page.request.post("/api/v1/inventory/spools", {
      data: {
        operation_id: "28dde6f5-23be-4728-9d6d-241fa34ecbac",
        name: "Live PLA",
        material: "PLA",
        initial_g: 500,
        remaining_g: 500,
      },
    });
    expect(created.ok(), await created.text()).toBeTruthy();
    const row = page.getByRole("row", { name: /Live PLA/ });
    await expect(row).toContainText(/500\s*g/);
    const { id, revision } = await created.json();
    const updated = await page.request.post(`/api/v1/inventory/spools/${id}/weigh`, {
      data: {
        revision,
        operation_id: "21750935-c923-415c-8425-652a917da944",
        kind: "net",
        grams: 425,
        reason: "Measured",
      },
    });
    expect(updated.ok(), await updated.text()).toBeTruthy();
    await expect(row).toContainText(/425\s*g/);
  });
});
