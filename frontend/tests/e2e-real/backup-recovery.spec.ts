/**
 * A backup is only useful when the browser can restore real catalog rows and Artifact bytes.
 *
 * This deliberately destroys a fully ingested Model after taking a backup, restores through
 * the operator UI, and reads the recovered bytes through the public download endpoint.
 * A completed ZIP inspection is deliberately left unselected: its retained staging
 * lease used to block this restore despite there being no running import.
 */
import { execFileSync } from "node:child_process";
import { test, expect } from "./helpers";
import {
  backupFromAccepted,
  clickModelAction,
  completedJob,
  gcodeFor,
  openModelPage,
  signInAfterRestore,
  uploadGcodeModel,
  backupRow,
} from "./util";

test.describe("backup recovery", () => {
  test(
    "@critical restores a purged model with its Artifact bytes",
    { tag: ["@critical", "@pr-smoke"] },
    async ({ page }) => {
      const name = `e2e-backup-recovery-${Date.now()}`;
      const expectedBytes = Buffer.from(gcodeFor(name));

      // ── Persist a real Artifact ─────────────────────────────────────────────
      await uploadGcodeModel(page, name);
      const listing = await page.request.get("/api/v1/models");
      expect(listing.ok()).toBeTruthy();
      const model = (await listing.json()).find((item: { name: string }) => item.name === name);
      expect(model).toBeTruthy();
      const modelId = Number(model.id);

      // ── Create a restorable backup through the operator UI ─────────────────
      await page.goto("/settings?section=backup");
      const created = page.waitForResponse(
        (response) =>
          response.url().endsWith("/api/v1/backups") && response.request().method() === "POST",
      );
      await page.getByRole("button", { name: "Back up now" }).click();
      const metadata = await backupFromAccepted(page, await created);
      await expect(
        backupRow(page, metadata).getByRole("button", { name: "Restore", exact: true }),
      ).toBeVisible();

      const archive = execFileSync(
        "python3",
        [
          "-c",
          'import io,sys,zipfile; out=io.BytesIO(); z=zipfile.ZipFile(out,"w"); z.writestr("unused.gcode",sys.stdin.buffer.read()); z.close(); sys.stdout.buffer.write(out.getvalue())',
        ],
        { input: expectedBytes },
      );
      const inspected = await page.request.post("/api/v1/ingest/archive/inspect", {
        multipart: { file: { name: "unused.zip", mimeType: "application/zip", buffer: archive } },
      });
      await completedJob(page, inspected);

      // ── Remove the catalog row and owned bytes ──────────────────────────────
      await page.goto("/");
      await openModelPage(page, name);
      await clickModelAction(page, "Delete model");
      await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
      await page.goto("/settings?section=trash");
      await expect(
        page.getByRole("region", { name: "Deleted items" }).getByText(name),
      ).toBeVisible();
      await page.getByRole("button", { name: "Delete", exact: true }).click();
      await page.getByRole("button", { name: "Delete forever" }).click();
      await expect(page.getByText(name)).toHaveCount(0);
      expect((await page.request.get(`/api/v1/models/${modelId}`)).status()).toBe(404);

      // ── Restore through the real UI and prove the bytes came back ───────────
      await page.goto("/settings?section=backup");
      await backupRow(page, metadata).getByRole("button", { name: "Restore", exact: true }).click();
      const confirm = page
        .getByRole("dialog", { name: "Restore backup?" })
        .getByRole("button", { name: "Restore", exact: true });
      await expect(confirm).toBeEnabled();
      const [restored] = await Promise.all([
        page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === `/api/v1/backups/${metadata.backup_id}/restore` &&
            response.request().method() === "POST",
        ),
        confirm.click(),
      ]);
      expect(restored.status()).toBe(200);
      await signInAfterRestore(page);

      await expect
        .poll(async () => (await page.request.get(`/api/v1/models/${modelId}`)).status())
        .toBe(200);
      const detail = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
      expect(detail.name).toBe(name);
      expect(detail.files).toHaveLength(1);
      const download = await page.request.get(`/api/v1/files/${detail.files[0].id}/download`);
      expect(download.ok()).toBeTruthy();
      expect(await download.body()).toEqual(expectedBytes);

      // ── Leave the shared real-E2E database clean ────────────────────────────
      expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
      expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).status()).toBe(200);
      const source = new URLSearchParams({ source_ref: metadata.source_ref });
      expect(
        (await page.request.delete(`/api/v1/backups/${metadata.backup_id}?${source}`)).ok(),
      ).toBeTruthy();
    },
  );
});
