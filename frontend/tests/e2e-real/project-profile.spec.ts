/** A real uploaded project's file estimates remain separate from observed print results. */
import { selectModelDetailTab } from "../model-detail-navigation";
import { execFileSync } from "node:child_process";
import { randomUUID, createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { test, expect } from "./helpers";
import { collapseNavigationSidebar } from "./util";

test.describe("project-profile", () => {
  test("shows saved settings for the selected project after import", async ({ page }) => {
    const backend = resolve("../backend");
    const models = new Set<number>();
    try {
      for (const printer of ["Profile printer A", "Profile printer B"]) {
        const name = `e2e-profile-${randomUUID()}`;
        const bytes = execFileSync(
          resolve(backend, ".venv/bin/python"),
          [
            "-c",
            'import sys; from tests.fixtures.three_mf_projects import build_profile_project; sys.stdout.buffer.write(build_profile_project({"print_settings_id":sys.argv[1],"printer_model":sys.argv[2],"filament_type":["PLA"],"layer_height":"0.2"},slices=\'<config><plate><metadata key="index" value="2"/><metadata key="prediction" value="600"/><metadata key="weight" value="12.5"/></plate></config>\'))',
            name,
            printer,
          ],
          { cwd: backend },
        );
        const accepted = await page.request.post("/api/v1/ingest/model", {
          multipart: {
            file: { name: `${name}.3mf`, mimeType: "model/3mf", buffer: bytes },
            model_name: name,
          },
        });
        expect(accepted.status()).toBe(202);
        const { job_id } = await accepted.json();
        let modelId: number | null = null;
        await expect
          .poll(
            async () => {
              const job = await (await page.request.get(`/api/v1/jobs/${job_id}`)).json();
              modelId = job.model_id;
              return job.state;
            },
            { timeout: 60000 },
          )
          .toBe("completed");
        if (modelId === null) throw new Error("Import has no Model receipt");
        models.add(modelId);
        const model = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
        const artifact = model.files.find(
          (file: { sha256: string }) =>
            file.sha256 === createHash("sha256").update(bytes).digest("hex"),
        );
        expect(artifact).toBeDefined();
        await page.goto(`/models/${modelId}?artifact=${artifact.id}`);
        await selectModelDetailTab(page, /^Files/);
        const profile = page.getByRole("region", { name: "3MF project settings" });
        await expect(profile).toHaveCount(0);
        await selectModelDetailTab(page, "Print settings");
        await expect(profile.getByText(printer, { exact: true })).toBeVisible({ timeout: 60000 });
        await expect(page.getByText(/This file contains mesh geometry only/)).toHaveCount(0);
        await expect(profile.getByText(/Estimates are not measured print results/)).toBeVisible();
        await expect(profile.getByText("10m 0s · 12.5 g")).toBeVisible();
        await page.reload();
        await expect(profile.getByText(printer, { exact: true })).toBeVisible();
        const original = await page.request.get(`/api/v1/files/${artifact.id}/download`);
        expect(
          createHash("sha256")
            .update(await original.body())
            .digest("hex"),
        ).toBe(artifact.sha256);
      }
    } finally {
      for (const id of models)
        expect((await page.request.delete(`/api/v1/models/${id}`)).status()).toBe(204);
    }
  });
  test("reviews a converted 3MF before saving or opening it in the target slicer", async ({
    page,
  }, testInfo) => {
    const health = await (await page.request.get("/api/v1/health/details")).json();
    test.skip(
      !health.capabilities.project_conversion,
      "The browser backend needs the native 3MF converter",
    );

    const name = `e2e-conversion-${randomUUID()}`;
    const fixture = resolve("../backend/tests/fixtures/project-conversion/orca-2.5.3.3mf");
    const source = await readFile(fixture);
    const accepted = await page.request.post("/api/v1/ingest/model", {
      multipart: {
        file: { name: `${name}.3mf`, mimeType: "model/3mf", buffer: source },
        model_name: name,
      },
    });
    expect(accepted.status()).toBe(202);
    const { job_id } = await accepted.json();
    let modelId: number | null = null;
    let fileId: number | null = null;
    await expect
      .poll(async () => {
        const job = await (await page.request.get(`/api/v1/jobs/${job_id}`)).json();
        modelId = job.model_id;
        fileId = job.file_id;
        return job.state;
      })
      .toBe("completed");
    if (modelId === null || fileId === null)
      throw new Error("Import has no Model and Artifact receipt");
    try {
      await expect
        .poll(async () => {
          const result = await page.request.get(`/api/v1/files/${fileId}/project-profile`);
          return (await result.json()).profile?.slicer;
        })
        .toBe("orca_slicer");
      await page.goto(`/models/${modelId}?artifact=${fileId}`);
      await collapseNavigationSidebar(page);
      await selectModelDetailTab(page, /^Files/);

      const conversionRequests: string[] = [];
      page.on("request", (request) => {
        if (request.url().includes("acknowledged_report=")) conversionRequests.push(request.url());
      });
      const actions = page.getByRole("button", { name: `Actions for ${name}.3mf` });
      await actions.click();
      await page.getByRole("menuitem", { name: "Download for Bambu Studio" }).click();
      const dialog = page.getByRole("dialog", { name: "Conversion report" });
      await expect(dialog).toBeVisible();
      const download = dialog.getByRole("button", { name: "Download converted project" });
      await expect(download).toBeDisabled();
      await expect(dialog.locator("details")).toHaveCount(0);
      await expect(dialog.getByRole("tab", { name: /^Changes/ })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await expect(dialog.getByText("skin_infill_line_width", { exact: true })).toBeVisible();
      await page.screenshot({ path: testInfo.outputPath("conversion-review.png") });
      await dialog.getByRole("tab", { name: /^Not checked/ }).click();
      await expect(
        dialog.getByRole("tabpanel", { name: "Not checked" }).getByText(/copied as saved/),
      ).toBeVisible();
      await expect(dialog.getByRole("checkbox", { name: /I understand/ })).toBeInViewport();
      await expect(download).toBeInViewport();
      expect(conversionRequests).toEqual([]);

      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toHaveCount(0);
      expect(conversionRequests).toEqual([]);
      await actions.click();
      await page.getByRole("menuitem", { name: "Download for Bambu Studio" }).click();
      await dialog.getByRole("checkbox", { name: /I understand/ }).check();
      const saved = page.waitForEvent("download");
      await download.click();
      expect((await saved).suggestedFilename()).toBe(`${name} (Converted for Bambu Studio).3mf`);
      expect(conversionRequests).toHaveLength(1);

      await page.getByRole("button", { name: "Open in slicer" }).last().click();
      await page.getByRole("menuitem", { name: "Bambu Studio" }).click();
      const open = dialog.getByRole("button", { name: "Open in Bambu Studio" });
      await expect(open).toBeDisabled();
      await dialog.getByRole("checkbox", { name: /I understand/ }).check();
      const handoff = page.waitForResponse(
        (response) =>
          response.url().includes("/slicer-url?") &&
          response.url().includes("acknowledged_report="),
      );
      await open.click();
      const link = await (await handoff).json();
      const opened = await page.request.get(link.url);
      expect(opened.status()).toBe(200);
      expect(await opened.body()).toEqual(await readFile(await (await saved).path()));
      const original = await page.request.get(`/api/v1/files/${fileId}/download`);
      expect(await original.body()).toEqual(source);
    } finally {
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
    }
  });
});
