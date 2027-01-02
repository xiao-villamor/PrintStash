/** Installation switches and a personal default determine which engine opens a new plate. */
import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { printerCommands } from "../harness/installation";
import { boxStl, collapseNavigationSidebar, openModelPage, uploadModel } from "../util";
import { expect, SOURCE_ADMIN, test } from "./fixtures";

test.describe("Optional slicing installations", () => {
  test("restricts engine switches to locally installed slicers", async ({ site }) => {
    const registry = test.info().outputPath("providers.json");
    const source = {
      runner: resolve("../backend/tests/fakes/slicer.py"),
      config: resolve("../backend/tests/fixtures/slicing.json"),
    };
    await writeFile(
      registry,
      JSON.stringify({
        providers: [
          { ...source, id: "local", execution: "server", label: "OrcaSlicer", enabled: true },
          { ...source, id: "desk", execution: "desktop", label: "Workstation", enabled: true },
          {
            ...source,
            id: "hidden",
            execution: "container",
            label: "Retired engine",
            enabled: false,
          },
        ],
      }),
    );
    const installation = await site.install("engine-settings", SOURCE_ADMIN, {
      env: { VAULT_SLICING_PROVIDERS: registry },
    });
    const page = await site.signIn(installation, SOURCE_ADMIN);
    await page.goto("/settings?section=api");
    await collapseNavigationSidebar(page);
    const card = page.getByRole("group", { name: "Slicing engines" });
    const choose = card.getByRole("combobox", { name: "Default engine" });
    const toggle = card.getByRole("switch", { name: "Workstation" });
    await test.step("Choose a personal default", async () => {
      await expect(toggle).toBeChecked();
      await expect(card.getByText("Retired engine")).toHaveCount(0);
      await choose.selectOption("desk");
      await expect(choose).toHaveValue("desk");
      await page.reload();
      await collapseNavigationSidebar(page);
      await expect(choose).toHaveValue("desk");
    });
    await test.step("Narrow the installation and restore it", async () => {
      await toggle.click();
      await expect(toggle).not.toBeChecked();
      await expect(choose).toHaveValue("");
      await expect(card.getByText(/default engine is unavailable/i)).toBeVisible();
      const disabled = await page.request.get("/api/v1/slicing/profiles?engine_id=desk");
      expect(disabled.status()).toBe(404);
      await toggle.click();
      await expect(choose).toHaveValue("desk");
      await expect(toggle).toBeEnabled();
    });
    await test.step("Open a new Library plate with the saved choice", async () => {
      const name = `settings-cube-${Date.now()}`;
      await uploadModel(page, name, {
        gcode: false,
        meshFile: {
          name: name + ".stl",
          mimeType: "model/stl",
          buffer: Buffer.from(boxStl(name, [0, 0, 0], [20, 20, 20])),
        },
      });
      await openModelPage(page, name);
      await collapseNavigationSidebar(page);
      await page.getByRole("button", { name: "Slice", exact: true }).click();
      await expect(page.getByRole("combobox", { name: "Engine", exact: true })).toHaveValue("desk");
      expect(printerCommands(installation.home)).toEqual([]);
    });
  });
});
