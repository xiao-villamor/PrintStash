/** Model evidence and queue history read from the actual projected vault. */
import type { Page } from "@playwright/test";
import type { ComparisonInsight, OperationalInsight } from "../../../src/lib/api/insights";
import { test, expect } from "../helpers";
import { collapseNavigationSidebar, completedJob, gcodeFor } from "../util";

const port = Number(process.env.PLAYWRIGHT_MOCK_PRINTER_PORT ?? 7530);

async function createPrinter(page: Page, name: string) {
  const response = await page.request.post("/api/v1/printers", {
    data: { name, provider: "moonraker", moonraker_url: `http://127.0.0.1:${port}` },
  });
  expect(response.ok()).toBe(true);
  const created: { id: number } = await response.json();
  return created.id;
}

async function modelFixture(page: Page, name: string, material = "PLA") {
  const imported = await page.request.post("/api/v1/ingest/orca", {
    multipart: {
      model_name: name,
      file: {
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(`${gcodeFor(name)}\n; filament_type = ${material}\n`),
      },
    },
  });
  await completedJob(page, imported);
  const { job_id }: { job_id: string } = await imported.json();
  const record = await page.request.get(`/api/v1/jobs/${job_id}`);
  expect(record.ok()).toBe(true);
  const job: { model_id: number | null; file_id: number | null } = await record.json();
  if (!job.model_id || !job.file_id) throw new Error("G-code revision did not import");
  return { path: `/api/v1/models/${job.model_id}`, modelId: job.model_id, fileId: job.file_id };
}

async function recordPrints(
  page: Page,
  model: Awaited<ReturnType<typeof modelFixture>>,
  printerId: number,
  states: readonly ("completed" | "failed")[],
  hoursAgo = 1,
) {
  const finishedAt = new Date(Date.now() - hoursAgo * 3_600_000).toISOString();
  for (const state of states) {
    const result = await page.request.post(`${model.path}/print-jobs`, {
      data: {
        printer_id: printerId,
        file_id: model.fileId,
        state,
        finished_at: finishedAt,
      },
    });
    expect(result.ok()).toBe(true);
  }
}

test.describe("Print insights", () => {
  test("keeps a model insight vote after reloading the statistics panel", async ({
    page,
  }, testInfo) => {
    const name = `insight-${Date.now()}`;
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const target = await createPrinter(page, `${name}-target`);
    const reference = await createPrinter(page, `${name}-reference`);
    const model = await modelFixture(page, name);
    const unrelated = await modelFixture(page, `${name}-petg`, "PETG");
    try {
      await recordPrints(page, unrelated, target, ["completed"], 72);
      await recordPrints(
        page,
        model,
        target,
        Array.from({ length: 30 }, () => "failed"),
      );
      await recordPrints(
        page,
        model,
        reference,
        Array.from({ length: 30 }, () => "completed"),
      );
      const segmentLabel = "Material · PLA";
      const segmentTitle = "With PLA";
      const readFindings = async () => {
        const response = await page.request.get(`/api/v1/analytics/insights?printer_id=${target}`);
        expect(response.ok()).toBe(true);
        const catalog: (ComparisonInsight | OperationalInsight)[] = await response.json();
        const findings = catalog.filter((finding) => "kind" in finding);
        const modelFinding = findings.find(
          (finding) =>
            finding.kind === "model_failure" &&
            finding.model_id === model.modelId &&
            finding.model_name === name,
        );
        const segmentFinding = findings.find(
          (finding) => finding.kind === "segment_failure" && finding.label === segmentLabel,
        );
        if (!modelFinding || !segmentFinding) throw new Error("Missing model or PLA finding");
        return { modelFinding, segmentFinding };
      };
      await expect(async () => {
        await readFindings();
      }).toPass({ timeout: 45_000 });
      const { modelFinding, segmentFinding } = await readFindings();
      expect(modelFinding.id).not.toBe(segmentFinding.id);
      expect(modelFinding.helpful).toBeNull();
      expect(segmentFinding.helpful).toBeNull();
      const panel = page.getByRole("region", { name: `${name}-target`, exact: true });
      const findingRow = (title: string) =>
        panel.getByRole("row").filter({ has: page.getByRole("rowheader", { name: title }) });
      const modelTitle = `Model · ${name}`;
      const modelRow = findingRow(modelTitle);
      const segmentRow = findingRow(segmentTitle);

      await test.step("Compare the model and PLA evidence for the target printer", async () => {
        const dailySeries = async (id: number) => {
          const response = await page.waitForResponse((response) => {
            const url = new URL(response.url());
            return (
              url.pathname === "/api/v1/analytics/metrics/success_rate/series" &&
              url.searchParams.get("insight_id") === String(id)
            );
          });
          expect(response.ok()).toBe(true);
          expect(await response.json()).toMatchObject({
            insight_id: id,
            rows: [{ values: { observation: { numerator: 30, denominator: 30 } } }],
          });
        };
        await Promise.all([
          dailySeries(modelFinding.id),
          dailySeries(segmentFinding.id),
          (async () => {
            await page.goto(`/statistics?tab=insights&insight=printer:${target}`);
            await segmentRow.getByRole("button", { name: segmentTitle, exact: true }).click();
            await modelRow.getByRole("button", { name: modelTitle, exact: true }).click();
          })(),
        ]);
        await expect(modelRow).toContainText("100% 30 of 30 failed");
        await expect(modelRow).toContainText("0% 0 of 30 failed");
        await expect(
          page.getByRole("application", { name: `${modelTitle}, day by day` }),
        ).toBeVisible();
        await page.screenshot({ path: testInfo.outputPath("insight-series.png") });
      });

      const actions = { name: `Actions for ${modelTitle}`, exact: true };
      const trigger = modelRow.getByRole("button", actions);
      const menu = page.getByRole("menu", actions);
      const vote = menu.getByRole("menuitemcheckbox", { name: "Helpful", exact: true });
      await test.step("Rate the model finding with the keyboard", async () => {
        await expect(trigger).toHaveAttribute("aria-expanded", "false");
        await trigger.press("Enter");
        await expect(trigger).toHaveAttribute("aria-expanded", "true");
        await expect(vote).toHaveAttribute("aria-checked", "false");
        const saved = page.waitForResponse(
          (response) =>
            response.request().method() === "PUT" &&
            new URL(response.url()).pathname ===
              `/api/v1/analytics/insights/${modelFinding.id}/feedback`,
        );
        await vote.press("Enter");
        expect((await saved).status()).toBe(204);
        await expect(menu).toBeHidden();
        await expect(trigger).toHaveAttribute("aria-expanded", "false");
        await expect(trigger).toBeFocused();
        await page.keyboard.press("Space");
        await expect(vote).toHaveAttribute("aria-checked", "true");
      });

      await test.step("Read the saved model vote after reload", async () => {
        await page.reload();
        await trigger.press("Enter");
        await expect(vote).toHaveAttribute("aria-checked", "true");
        expect(await readFindings()).toMatchObject({
          modelFinding: { id: modelFinding.id, helpful: true },
          segmentFinding: { id: segmentFinding.id, helpful: null },
        });
        await page.screenshot({ path: testInfo.outputPath("insight-saved-vote.png") });
      });
    } finally {
      await page.request.delete(model.path);
      await page.request.delete(unrelated.path);
      await page.request.delete(`/api/v1/printers/${target}`);
      await page.request.delete(`/api/v1/printers/${reference}`);
    }
  });

  test("shows previous failures in the queue composer", async ({ page }, testInfo) => {
    const name = `queue-risk-${Date.now()}`;
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const printer = await createPrinter(page, name);
    const model = await modelFixture(page, `${name}-model`);
    try {
      await recordPrints(page, model, printer, ["failed", "failed", "failed", "completed"]);
      await expect(async () => {
        const response = await page.request.get(
          `/api/v1/fleet/queue-advice?file_id=${model.fileId}&printer_id=${printer}`,
        );
        expect(await response.json()).toMatchObject({ risk: { failed: 3, completed: 1 } });
      }).toPass({ timeout: 30_000 });
      await page.goto(`/models/${model.modelId}`);
      await page.getByRole("tab", { name: /^Print/ }).click();
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await dialog.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: new RegExp(`^${name}\\b`) }).click();
      await expect(
        dialog.getByText("3 of 4 previous prints failed with this combination."),
      ).toBeVisible();
      await expect(dialog.getByRole("link", { name: "View print history" })).toHaveAttribute(
        "href",
        `/printers/${printer}?tab=jobs`,
      );
      await expect(dialog.getByRole("button", { name: "Add to queue", exact: true })).toBeEnabled();
      await page.screenshot({ path: testInfo.outputPath("queue-history-advice.png") });
    } finally {
      await page.request.delete(model.path);
      await page.request.delete(`/api/v1/printers/${printer}`);
    }
  });
});
