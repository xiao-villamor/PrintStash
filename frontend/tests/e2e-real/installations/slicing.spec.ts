/** An optional local runner produces a private preview before an operator saves a Revision. */
import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import type { ModelRead } from "@/types";
import type { SliceStatus } from "@/types/slicing";
import { printerCommands } from "../harness/installation";
import { boxStl, collapseNavigationSidebar, openModelPage, uploadModel } from "../util";
import { expect, SOURCE_ADMIN, test } from "./fixtures";
import type { Page } from "../helpers";

const runner = {
  env: {
    VAULT_SLICING_RUNNER: resolve("../backend/tests/fakes/slicer.py"),
    VAULT_SLICING_CONFIG: resolve("../backend/tests/fixtures/slicing.json"),
  },
};

async function projectRunner() {
  const source = await readFile(runner.env.VAULT_SLICING_CONFIG, "utf8");
  const config: { profiles: [{ id: string }] } = JSON.parse(source);
  const [base] = config.profiles;
  const file = test.info().outputPath("profiles.json");
  await writeFile(
    file,
    JSON.stringify({
      ...config,
      capabilities: ["multicolor", "color_paint", "support_paint", "object_settings", "modifiers"],
      profiles: [
        {
          ...base,
          machine: "Bambu Lab X1 Carbon 0.4 nozzle",
          machine_model: "Bambu Lab X1 Carbon",
          multicolor: true,
          expert_defaults: { initial_layer_print_height: 0.2, ironing_speed: 30 },
          initial_layer_height_range_mm: [0.1, 0.28],
        },
        { ...base, id: "single", sha256: "c".repeat(64) },
      ],
    }),
  );
  return { env: { ...runner.env, VAULT_SLICING_CONFIG: file } };
}

async function openProjectSource(page: Page, format: "3mf" | "step") {
  const threeMf = format === "3mf";
  const source = threeMf ? "project-conversion/orca-2.5.3.3mf" : "cascadio_material.stp";
  const name = `slicing-${format}-${Date.now()}`;
  await uploadModel(page, name, {
    gcode: false,
    meshFile: {
      name: name + (threeMf ? ".3mf" : ".stp"),
      mimeType: threeMf ? "model/3mf" : "model/step",
      buffer: await readFile(resolve("../backend/tests/fixtures", source)),
    },
  });
  await openModelPage(page, name);
  await collapseNavigationSidebar(page);
  const path = `/api/v1${new URL(page.url()).pathname}`;
  const sourceFile = (await readModel(page, path)).files.find((file) => file.file_type === format);
  if (!sourceFile) throw new Error("Missing uploaded project");
  await page.getByRole("button", { name: "Slice", exact: true }).click();
  const dialog = page.getByRole("dialog", {
    name: threeMf ? "Open 3MF project" : "Open STEP model",
  });
  await expect(dialog).toBeVisible({ timeout: 30_000 });
  return { path, sourceFile, dialog };
}

async function reviewedResult(page: Page) {
  await page.getByRole("button", { name: "Slice plate", exact: true }).click();
  await expect(page.getByRole("spinbutton", { name: "Layer number" })).toHaveValue("3", {
    timeout: 30_000,
  });
  const id = new URL(page.url()).searchParams.get("sliceId");
  expect(id).toBeTruthy();
  const reply = await page.request.get(`/api/v1/slicing/requests/${id}`);
  expect(reply.ok()).toBe(true);
  const { plan, stage, revision_file_id }: SliceStatus = await reply.json();
  expect(stage).toBe("completed");
  expect(revision_file_id).toBeNull();
  return plan;
}

async function openCube(page: Page) {
  const name = `slicing-${Date.now()}`;
  await uploadModel(page, name, {
    gcode: false,
    meshFile: {
      name: `${name}.stl`,
      mimeType: "model/stl",
      buffer: Buffer.from(boxStl(name, [0, 0, 0], [20, 20, 20])),
    },
  });
  await openModelPage(page, name);
  await collapseNavigationSidebar(page);
  const modelPath = `/api/v1${new URL(page.url()).pathname}`;
  await page.getByRole("button", { name: "Slice", exact: true }).click();
  return modelPath;
}

async function dragPart(page: Page) {
  const bed = page.getByRole("img", { name: "Interactive build plate" });
  await page.getByRole("button", { name: "Top", exact: true }).click();
  const box = await bed.locator("canvas").boundingBox();
  expect(box).toBeTruthy();
  const x = box!.x + box!.width / 2;
  const y = box!.y + box!.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 55, y + 20, { steps: 2 });
  await page.keyboard.press("Control+r");
  await expect(page.getByRole("button", { name: "Slice plate", exact: true })).toBeEnabled();
  await page.keyboard.press("Escape");
  await page.mouse.up();
  await expect(page.getByRole("button", { name: "Undo", exact: true })).toBeDisabled();
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 95, y - 25, { steps: 4 });
  await page.mouse.up();
  await page.keyboard.press("m");
  const xField = page.getByRole("spinbutton", { name: "X position in mm" });
  const yField = page.getByRole("spinbutton", { name: "Y position in mm" });
  expect(Number(await xField.inputValue())).toBeGreaterThan(10);
  expect(Number(await yField.inputValue())).toBeGreaterThan(2);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(xField).toHaveValue("0");
  await expect(yField).toHaveValue("0");
  const handle = x + box!.height * 0.095;
  await page.mouse.move(handle, y);
  await page.mouse.down();
  await page.keyboard.down("Shift");
  await page.mouse.move(handle + 75, y + 71, { steps: 4 });
  await page.mouse.up();
  await page.keyboard.up("Shift");
  const snapped = Number(await xField.inputValue());
  expect(snapped).toBeGreaterThan(10);
  expect(Number.isInteger(snapped)).toBe(true);
  await expect(yField).toHaveValue("0");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(xField).toHaveValue("0");
  await page.keyboard.press("Escape");
}

async function duplicateFromPlate(page: Page) {
  const bed = page.getByRole("img", { name: "Interactive build plate" });
  const canvas = bed.locator("canvas");
  const menu = page.getByRole("menu", { name: "Object 1 actions" });
  const size = await canvas.boundingBox();
  expect(size).toBeTruthy();
  await canvas.click({ button: "right", position: { x: 16, y: size!.height / 2 } });
  await expect(menu).toHaveCount(0);
  await canvas.click({ button: "right" });
  await expect(menu.getByRole("menuitem", { name: "Remove from plate" })).toBeDisabled();
  await menu.getByRole("menuitem", { name: "Duplicate" }).click();
  const parts = page.getByRole("group", { name: "Objects on plate" }).getByRole("button");
  await expect(parts).toHaveCount(2);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(parts).toHaveCount(0);
  await bed.press("Shift+F10");
  await expect(menu.getByRole("menuitem", { name: "Center" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(bed).toBeFocused();
}

async function readModel(page: Page, path: string): Promise<ModelRead> {
  const response = await page.request.get(path);
  expect(response.ok()).toBe(true);
  return response.json();
}

test.describe("Optional slicing", () => {
  test("keeps the Library usable without an engine", async ({ site }) => {
    const installation = await site.install("ordinary", SOURCE_ADMIN);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await openCube(page);

    await expect(page.getByRole("heading", { name: "Slicing is optional" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Installation guide" })).toBeVisible();
    await page.getByRole("button", { name: "Open in slicer" }).click();
    await expect(page.getByRole("menuitem", { name: "OrcaSlicer" })).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Back to model" }).click();
    await expect(page.getByRole("button", { name: "Open in slicer" })).toBeVisible();
  });

  test("shows every process tab within the German inspector", async ({ site }) => {
    const installation = await site.install("german", SOURCE_ADMIN, await projectRunner());
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await openCube(page);
    await page.getByRole("radio", { name: "Expert", exact: true }).click();
    await expect(page.getByRole("tab", { name: "Multimaterial" })).toBeVisible();
    await page.evaluate(() => localStorage.setItem("printstash.locale", "de"));
    await page.reload();
    const tabs = page.getByRole("tablist", { name: "Druckeinstellungen" });
    await expect(tabs.getByRole("tab")).toHaveCount(6);
    await page.evaluate(() => document.fonts.ready);
    expect(await tabs.evaluate((list) => list.scrollWidth - list.clientWidth)).toBe(0);
    const other = tabs.getByRole("tab", { name: "Sonstiges" });
    await other.click();
    await expect(other).toHaveAttribute("aria-selected", "true");
    expect(await tabs.evaluate((list) => list.scrollLeft)).toBe(0);
    expect(printerCommands(installation.home)).toEqual([]);
  });

  test("explains why colored STL requires a plain export", async ({ site }) => {
    const installation = await site.install("attributed", SOURCE_ADMIN, runner);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const name = `colored-${Date.now()}`;
    await uploadModel(page, name, {
      gcode: false,
      meshFile: {
        name: name + ".stl",
        mimeType: "model/stl",
        buffer: await readFile("../testdata/Calibration Cube.stl"),
      },
    });
    await openModelPage(page, name);
    await collapseNavigationSidebar(page);
    await page.getByRole("button", { name: "Slice", exact: true }).click();
    await expect(
      page.getByText("This STL contains color or face data", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText(/Export a plain STL to continue/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Slice plate", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Back to model" }).click();
    await expect(page.getByRole("button", { name: "Slice", exact: true })).toBeVisible();
    expect(printerCommands(installation.home)).toEqual([]);
  });

  test("restores every plate from the reviewed slice", async ({ site }) => {
    const installation = await site.install("separate-plates", SOURCE_ADMIN, runner);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const path = await openCube(page);
    const first = page.getByRole("tab", { name: "Plate 1" });
    const second = page.getByRole("tab", { name: "Plate 2" });
    const parts = page.getByRole("group", { name: "Objects on plate" }).getByRole("button");
    const strength = page.getByRole("tab", { name: /^Strength/ });
    const walls = page.getByRole("spinbutton", { name: "Wall loops" });
    await page.getByRole("button", { name: "Duplicate", exact: true }).click();
    await expect(parts).toHaveCount(2);
    await page.getByRole("button", { name: "Add plate", exact: true }).click();
    await expect(second).toHaveAttribute("aria-selected", "true");
    await expect(parts).toHaveCount(0);
    await first.click();
    await page.getByRole("combobox", { name: "Move to plate…" }).selectOption("2");
    await expect(second).toHaveAttribute("aria-selected", "true");
    await expect(parts).toHaveCount(2);
    await page.getByRole("button", { name: "Undo", exact: true }).click();
    await expect(parts).toHaveCount(0);
    await first.click();
    await expect(parts).toHaveCount(2);
    await second.click();
    await page.getByRole("radio", { name: "Advanced", exact: true }).click();
    await strength.click();
    await walls.fill("4");
    await walls.blur();
    await page.getByRole("button", { name: "Slice plate", exact: true }).click();
    await expect(page.getByRole("spinbutton", { name: "Layer number" })).toHaveValue("3", {
      timeout: 30_000,
    });
    await page.reload();
    await collapseNavigationSidebar(page);
    await expect(second).toHaveAttribute("aria-selected", "true");
    await first.click();
    await expect(parts).toHaveCount(2);
    await expect(page.getByRole("button", { name: "Preview", exact: true })).toBeDisabled();
    await strength.click();
    await expect(walls).toHaveValue("2");
    await second.click();
    await expect(walls).toHaveValue("4");
    await expect(parts).toHaveCount(0);
    await page.getByRole("button", { name: "Preview", exact: true }).click();
    await expect(page.getByRole("spinbutton", { name: "Layer number" })).toHaveValue("3");
    expect((await readModel(page, path)).files).toHaveLength(1);
  });

  test("slices every tab into a separately reviewable result", async ({ site }) => {
    const installation = await site.install("batch", SOURCE_ADMIN, runner);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const path = await openCube(page);
    const layers = page.getByRole("spinbutton", { name: "Layer number" });
    const first = page.getByRole("tab", { name: "Plate 1" });
    const second = page.getByRole("tab", { name: "Plate 2" });
    await page.getByRole("button", { name: "Add plate", exact: true }).click();
    await expect(second).toHaveAttribute("aria-selected", "true");
    await page.getByRole("radio", { name: "Advanced", exact: true }).click();
    await page.getByRole("tab", { name: /^Strength/ }).click();
    const walls = page.getByRole("spinbutton", { name: "Wall loops" });
    await walls.fill("4");
    await walls.blur();
    const move = page.getByRole("button", { name: "Move", exact: true });
    await move.click();
    const x = page.getByRole("spinbutton", { name: "X position in mm" });
    await x.fill("80");
    await x.press("Enter");
    await expect(x).toHaveValue("80");
    await move.click();
    await first.click();
    await page.getByRole("button", { name: "Top", exact: true }).click();
    await page.getByRole("button", { name: "Fit object", exact: true }).click();
    await page.getByRole("button", { name: "Slicing options" }).click();
    await expect(page.getByText(/Keep this tab open/)).toBeVisible();
    await page.getByRole("menuitem", { name: "Slice all" }).click();
    await expect(layers).toHaveValue("3", { timeout: 30_000 });
    await expect(second).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText(/4 walls · 15% infill/)).toBeVisible();
    const secondId = new URL(page.url()).searchParams.get("sliceId");
    expect(secondId).toBeTruthy();
    await page.getByRole("button", { name: "Prepare", exact: true }).click();
    const canvas = page.getByRole("img", { name: "Interactive build plate" }).locator("canvas");
    await canvas.click({ button: "right" });
    await expect(page.getByRole("menu", { name: "Object 1 actions" })).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Preview", exact: true }).click();
    await first.click();
    await expect(page.getByText(/2 walls · 15% infill/)).toBeVisible();
    await expect(layers).toHaveValue("3");
    const firstId = new URL(page.url()).searchParams.get("sliceId");
    expect(firstId).toBeTruthy();
    expect(firstId).not.toEqual(secondId);
    await second.click();
    await expect(page.getByText(/4 walls · 15% infill/)).toBeVisible();
    await expect(layers).toHaveValue("3");
    expect(new URL(page.url()).searchParams.get("sliceId")).toBe(secondId);
    for (const [id, count] of [
      [firstId, 2],
      [secondId, 4],
    ]) {
      const file = await page.request.get(`/api/v1/slicing/requests/${id}/gcode`);
      expect(file.ok()).toBe(true);
      expect(await file.text()).toContain("; wall_loops = " + count);
    }
    await page.getByRole("button", { name: "Slice history" }).click();
    const history = page.getByRole("dialog");
    await expect(history.getByText(/Plate 1.*2 walls/)).toBeVisible();
    await expect(history.getByText(/Plate 2.*4 walls/)).toBeVisible();
    expect((await readModel(page, path)).files).toHaveLength(1);
    expect(printerCommands(installation.home)).toEqual([]);
  });

  test("saves a reviewed Library STL slice as an unpromoted Revision", async ({ site }) => {
    const installation = await site.install("slicing", SOURCE_ADMIN, runner);
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const path = await openCube(page);
    const before = await readModel(page, path);
    const source = before.files[0];
    const layers = page.getByRole("spinbutton", { name: "Layer number" });
    const strength = page.getByRole("tab", { name: /^Strength/ });
    const walls = page.getByRole("spinbutton", { name: "Wall loops" });

    await test.step("Edit the plate and validate the installed preset", async () => {
      await expect(page.getByText("Ready to slice", { exact: true })).toBeVisible();
      await dragPart(page);
      await duplicateFromPlate(page);
      await page.getByRole("button", { name: "Duplicate", exact: true }).click();
      await expect(
        page.getByRole("group", { name: "Objects on plate" }).getByRole("button"),
      ).toHaveCount(2);
      await page.getByRole("button", { name: "Undo", exact: true }).click();
      await expect(
        page.getByRole("group", { name: "Objects on plate" }).getByRole("button"),
      ).toHaveCount(0);
      await page.getByRole("radio", { name: /^Strong/ }).check();
      await expect(walls).toHaveValue("4");
      await expect(page.getByRole("spinbutton", { name: "Sparse infill density" })).toHaveValue(
        "25",
      );
      await page.getByRole("radio", { name: "Advanced", exact: true }).click();
      await strength.click();
      await walls.fill("3");
      await walls.blur();
      await page.getByRole("button", { name: "Validate", exact: true }).click();
      await expect(page.getByText("Configuration validated", { exact: true })).toBeVisible();
    });

    await test.step("Review the private toolpath before saving", async () => {
      await walls.press("Control+r");
      await expect(layers).toHaveValue("3", { timeout: 30_000 });
      await page.getByRole("button", { name: "Previous layer" }).click();
      await expect(layers).toHaveValue("2");
      await page.getByRole("tab", { name: "Cost breakdown" }).click();
      await expect(page.getByText("Preset material estimate")).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Save revision", exact: true }),
      ).toBeInViewport();
      await page.getByRole("button", { name: "Prepare", exact: true }).click();
      await expect(strength).toHaveAttribute("aria-selected", "true");
      await expect(walls).toHaveValue("3");
      await page.getByRole("button", { name: "Preview", exact: true }).click();
      await page.getByRole("tab", { name: "Layers", exact: true }).click();
      await expect(layers).toHaveValue("2");
      expect((await readModel(page, path)).files).toHaveLength(1);
      await page.getByRole("textbox", { name: "Revision name" }).fill("Three walls");
      await page.getByRole("button", { name: "Save revision", exact: true }).click();
      await expect(
        page.getByText("G-code saved to this design version.", { exact: true }),
      ).toBeVisible();
    });

    await test.step("Reload the saved result and verify the source version", async () => {
      await page.reload();
      await collapseNavigationSidebar(page);
      await expect(layers).toHaveValue("3", { timeout: 30_000 });
      await page.getByRole("button", { name: "Prepare", exact: true }).click();
      await strength.click();
      await expect(walls).toHaveValue("3");
      const model = await readModel(page, path);
      const revision = model.files.find((file) => file.file_type === "gcode");
      expect(revision).toMatchObject({
        design_version_id: source.design_version_id,
        revision_label: "Three walls",
        revision_status: "needs_test",
        is_recommended: false,
      });
      const output = await page.request.get(`/api/v1/files/${revision?.id}/download`);
      expect(await output.text()).toContain("; wall_loops = 3");
      await page.getByRole("button", { name: "Preview", exact: true }).click();
      const [download] = await Promise.all([
        page.waitForEvent("download"),
        page.getByRole("button", { name: "Export G-code" }).click(),
      ]);
      expect(await readFile(await download.path())).toEqual(await output.body());
      await page.getByRole("button", { name: "Slice history" }).click();
      const history = page.getByRole("dialog");
      await expect(history.getByText("Three walls")).toBeVisible();
      await expect(history.getByText(/3 walls · 25% infill/)).toBeVisible();
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "View revisions" }).click();
      await expect(page.getByRole("button", { name: /Three walls.*Needs test/ })).toBeVisible();
    });
  });

  test("reviews a multicolor 3MF before saving its original plates", async ({ site }) => {
    const installation = await site.install("project", SOURCE_ADMIN, await projectRunner());
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const { path, sourceFile, dialog } = await openProjectSource(page, "3mf");
    const plate1 = page.getByRole("tab", { name: "Plate 1" });
    const plate2 = page.getByRole("tab", { name: "Plate 2" });
    const tools = page.getByRole("button", { name: "Object tools" });
    const walls = page.getByRole("spinbutton", { name: "Wall loops" });
    await test.step("Choose a profile that can keep both material assignments", async () => {
      await expect(dialog.getByText("Two-part block")).toBeVisible();
      await expect(dialog.getByText("Rotated block")).toBeVisible();
      await expect(dialog.getByText(/Amber PLA/)).toBeVisible();
      await expect(dialog.getByText(/Cyan PLA/)).toBeVisible();
      const profile = dialog.getByRole("combobox", { name: "Slicing profile" });
      await profile.selectOption("single");
      await expect(dialog.getByRole("alert")).toContainText("can’t keep every assignment");
      await expect(dialog.getByRole("button", { name: "Open project" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "Open geometry only" })).toBeEnabled();
      await profile.selectOption("bench-04");
      await dialog.getByRole("button", { name: "Open project" }).click();
      await expect(plate1).toHaveAttribute("aria-selected", "true");
      await expect(walls).toHaveValue("3");
      await expect(page.getByRole("button", { name: "Add STL" })).toHaveCount(0);
      await tools.click();
      await expect(walls).toHaveValue("5");
      await page.getByRole("tab", { name: "Filaments" }).click();
      await expect(page.getByLabel("Filament 1 color")).toHaveValue("#ffaa00");
      await expect(page.getByLabel("Filament 2 color")).toHaveValue("#00c5d8");
      await page.getByRole("button", { name: "Back to print settings" }).click();
    });
    await test.step("Review the colored toolpath before saving", async () => {
      const plan = await reviewedResult(page);
      expect(plan.project).toMatchObject({ format: "3mf", acknowledged: true });
      expect(plan.source_file_id).toBe(sourceFile.id);
      expect(plan.source_sha256).toBe(sourceFile.sha256);
      expect(plan.configuration.objects[0].overrides?.wall_loops).toBe(5);
      expect(plan.configuration.other_plates[0]).toMatchObject({
        number: 2,
        objects: [{ source: 1, overrides: { wall_loops: 4 } }],
      });
      expect(plan.configuration.filaments?.map((item) => item.color)).toEqual([
        "#FFAA00",
        "#00C5D8",
      ]);
      await expect(page.getByRole("radio", { name: "Filaments" })).toBeChecked();
      const color = page.getByRole("button", { name: "Filament 2", exact: true });
      await expect(color).toContainText("#00C5D8");
      await color.click();
      await expect(color).toHaveAttribute("aria-pressed", "false");
      await page.getByRole("radio", { name: "Features", exact: true }).click();
      await expect(page.getByRole("button", { name: "Outer wall" })).toBeVisible();
      await page.getByRole("textbox", { name: "Revision name" }).fill("Amber assembly");
      await page.getByRole("button", { name: "Save revision", exact: true }).click();
      await expect(page.getByText("G-code saved to this design version.")).toBeVisible();
      const revision = (await readModel(page, path)).files.find((row) => row.file_type === "gcode");
      expect(revision).toMatchObject({
        revision_label: "Amber assembly",
        revision_status: "needs_test",
        is_recommended: false,
        design_version_id: sourceFile.design_version_id,
      });
    });
    await test.step("Restore the second plate from the saved plan", async () => {
      await page.reload();
      await collapseNavigationSidebar(page);
      await expect(page.getByRole("radio", { name: "Filaments" })).toBeChecked({ timeout: 30_000 });
      await plate2.click();
      await tools.click();
      await expect(walls).toHaveValue("4");
      await expect(page.getByRole("button", { name: "Use filament 2" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(printerCommands(installation.home)).toEqual([]);
    });
  });
  test("prepares a STEP part for multicolor slicing with an expert preset", async ({ site }) => {
    const installation = await site.install("solid", SOURCE_ADMIN, await projectRunner());
    const page = await site.signIn(installation, SOURCE_ADMIN);
    const { sourceFile, dialog } = await openProjectSource(page, "step");
    const slice = page.getByRole("button", { name: "Slice plate", exact: true });
    const undo = page.getByRole("button", { name: "Undo", exact: true });
    const redo = page.getByRole("button", { name: "Redo", exact: true });
    await test.step("Confirm the STEP dimensions and scale the part", async () => {
      await expect(
        dialog.getByText(/STEP solids are converted to a mesh in millimeters/),
      ).toBeVisible();
      await expect(dialog.getByText(/25.4.*mm/)).toBeVisible();
      await dialog.getByRole("button", { name: "Open project" }).click();
      await page.getByRole("button", { name: "Scale", exact: true }).click();
      const scale = page.getByRole("spinbutton", { name: "Scale", exact: true });
      await scale.fill("80");
      await scale.press("Enter");
      await undo.click();
      await expect(scale).toHaveValue("100");
      await redo.click();
      await expect(scale).toHaveValue("80");
      await page.getByRole("button", { name: "Top", exact: true }).click();
    });
    await test.step("Save and reapply an expert setting", async () => {
      await page.getByRole("radio", { name: "Expert", exact: true }).click();
      const first = page.getByRole("spinbutton", { name: "First layer height" });
      await first.fill("0.24");
      const presets = page.getByRole("button", { name: "Presets", exact: true });
      await presets.click();
      const library = page.getByRole("dialog", { name: "Process presets" });
      await library.getByRole("textbox", { name: "Preset name" }).fill("Thick first layer");
      await library.getByRole("button", { name: "Save preset" }).click();
      await expect(library.getByText("Thick first layer")).toBeVisible();
      await page.keyboard.press("Escape");
      await first.fill("0.2");
      await presets.click();
      await library.getByRole("button", { name: "Use settings" }).click();
      await expect(first).toHaveValue("0.24");
    });
    await test.step("Paint actual faces and check support readiness", async () => {
      await page.getByRole("button", { name: "Object tools" }).click();
      await page.getByRole("spinbutton", { name: "Wall loops" }).fill("4");
      await page.getByRole("tab", { name: "Filaments" }).click();
      await page.getByRole("button", { name: "Add filament" }).click();
      await page.getByLabel("Filament 2 color").fill("#3477ee");
      await page.getByRole("tab", { name: "Paint" }).click();
      await page
        .getByRole("combobox", { name: "Brush diameter" })
        .selectOption({ label: "One triangle" });
      const canvas = page.getByRole("img", { name: "Interactive build plate" }).locator("canvas");
      await canvas.click();
      await expect(page.getByText("Painted faces · 1")).toBeVisible();
      await expect(slice).toBeDisabled();
      await page.getByRole("button", { name: "Enable support", exact: true }).click();
      await page.getByRole("radio", { name: "Color", exact: true }).click();
      await page.getByRole("button", { name: "Use filament 2" }).click();
      await canvas.click();
      await expect(page.getByText("Painted faces · 1")).toBeVisible();
      await undo.click();
      await expect(page.getByText("Painted faces · 0")).toBeVisible();
      await redo.click();
      await expect(page.getByText("Painted faces · 1")).toBeVisible();
    });
    await test.step("Commit the modifier and review the durable plan", async () => {
      await page.getByRole("tab", { name: "Modifiers" }).click();
      await page.getByRole("button", { name: "Add volume", exact: true }).click();
      const x = page.getByRole("spinbutton", { name: "X center in mm" });
      await x.fill("1.5");
      await x.press("Enter");
      await page.getByRole("spinbutton", { name: "Sparse infill density" }).fill("30");
      await page.getByRole("button", { name: "Back to print settings" }).click();
      const plan = await reviewedResult(page);
      expect(plan.project).toMatchObject({ format: "step", acknowledged: true });
      expect(plan.source_sha256).toBe(sourceFile.sha256);
      expect(plan.configuration.settings).toMatchObject({
        enable_support: true,
        expert: { initial_layer_print_height: 0.24 },
      });
      expect(plan.configuration.objects[0]).toMatchObject({
        scale: 80,
        overrides: { wall_loops: 4 },
        colors: [{ filament: 2 }],
        supports: [{ mode: "enforce" }],
        modifiers: [{ kind: "modifier", x: 1.5, overrides: { sparse_infill_density: 30 } }],
      });
      await expect(page.getByRole("button", { name: "Filament 2", exact: true })).toContainText(
        "#3477EE",
      );
      expect(printerCommands(installation.home)).toEqual([]);
    });
  });
});
