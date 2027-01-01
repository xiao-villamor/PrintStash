/** An optional local runner produces a private preview before an operator saves a Revision. */
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import type { ModelRead } from "@/types";
import { collapseNavigationSidebar, openModelPage, uploadModel } from "../util";
import { expect, SOURCE_ADMIN, test } from "./fixtures";
import type { Page } from "../helpers";

const runner = {
  env: {
    VAULT_SLICING_RUNNER: resolve("../backend/tests/fakes/slicer.py"),
    VAULT_SLICING_CONFIG: resolve("../backend/tests/fixtures/slicing.json"),
  },
};

async function openCube(page: Page) {
  const name = `slicing-${Date.now()}`;
  await uploadModel(page, name, {
    gcode: false,
    meshFile: {
      name: `${name}.stl`,
      mimeType: "model/stl",
      buffer: await readFile("../testdata/Calibration Cube.stl"),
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
});
