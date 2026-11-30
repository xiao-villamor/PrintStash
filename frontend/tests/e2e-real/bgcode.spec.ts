/** An actual PrusaSlicer BGCODE can be inspected without changing its original bytes. */
import { readFile } from "node:fs/promises";
import { test, expect } from "./helpers";
import { openModelPage, modelCard } from "./util";

const API = `http://127.0.0.1:${process.env.PLAYWRIGHT_REAL_API_PORT ?? 8410}/api/v1`;

test.describe("BGCODE toolpath", () => {
  test("preserves the original through real layer inspection", async ({ page }, testInfo) => {
    const name = `PrusaSlicer preview ${Date.now()}`;
    const original = await readFile(
      new URL("../../../backend/tests/fixtures/bgcode/prusaslicer.bgcode", import.meta.url),
    );
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
      name: "cube.bgcode",
      mimeType: "application/octet-stream",
      buffer: original,
    });
    await dialog.getByRole("textbox", { name: "Model name", exact: true }).fill(name);
    const accepted = page.waitForResponse(
      (response) =>
        response.url().includes("/api/v1/artifact-uploads/") &&
        response.url().endsWith("/finalize") &&
        response.request().method() === "POST",
    );
    await dialog.getByRole("button", { name: /upload to library/i }).click();
    expect((await accepted).status()).toBe(200);
    await expect(dialog).toHaveCount(0);
    await expect(async () => {
      await page.reload();
      await expect(modelCard(page, name)).toBeVisible({ timeout: 5000 });
    }).toPass({ timeout: 60000 });
    await openModelPage(page, name);
    await page.getByRole("button", { name: "G-code", exact: true }).click();
    const controls = page.getByRole("complementary", { name: "Toolpath controls" });
    const slider = controls.getByRole("slider", { name: "Current layer" });
    await expect(slider).toBeVisible({ timeout: 30000 });
    // The upstream fixture has exactly 31 printed layers; travel lifts add none.
    expect(Number(await slider.getAttribute("max"))).toBe(30);
    await slider.focus();
    await slider.press("Home");
    await expect(slider).toHaveValue("0");
    await controls.getByRole("tab", { name: "View", exact: true }).click();
    const travel = controls.getByRole("button", { name: "Travel", exact: true });
    await travel.click();
    await expect(travel).toHaveAttribute("aria-pressed", "true");
    await page.screenshot({ path: testInfo.outputPath("bgcode-toolpath.png") });
    const modelId = Number(new URL(page.url()).pathname.split("/").pop());
    const model = await (await page.request.get(`${API}/models/${modelId}`)).json();
    const artifact = model.files.find(
      (file: { original_filename: string }) => file.original_filename === "cube.bgcode",
    );
    const downloaded = await page.request.get(`${API}/files/${artifact.id}/download`);
    expect(downloaded.ok()).toBeTruthy();
    expect(await downloaded.body()).toEqual(original);
  });
});
