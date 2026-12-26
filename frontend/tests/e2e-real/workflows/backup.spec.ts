/** A backup brings back what was lost, and nothing that was added after it. */
import { downloadNewBackup, openBackups, restoreFromSettings } from "../installations/library";
import { sha256 } from "../observer/api";
import {
  clickModelAction,
  gcodeFor,
  ingestModelFixture,
  modelCard,
  openModelPage,
  uploadGcodeModel,
} from "../util";
import { expect, test } from "./workflow";

test.describe("backup", () => {
  test("restores a Model that was deleted forever", async ({ workflow }) => {
    const kept = `kept-${workflow.run}`;
    const later = `later-${workflow.run}`;
    const page = await workflow.signIn(workflow.admin);
    await workflow.step(page, "Upload a Model", () => uploadGcodeModel(page, kept));
    const names = async () =>
      (await workflow.read(page, "models")).map(({ name }: { name: string }) => name);

    await workflow.step(page, "Back up and download the archive", async () => {
      const { name, bytes } = await downloadNewBackup(page);
      workflow.fact("archive", { name, size: bytes.length, sha256: sha256(bytes) });
    });
    const [backup] = await workflow.read(page, "backups");
    workflow.fact("backup", backup);

    await workflow.step(page, "Delete the Model forever", async () => {
      await page.goto("/?type=all");
      await openModelPage(page, kept);
      await clickModelAction(page, "Delete model");
      await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
      await page.goto("/settings?section=trash");
      await page
        .getByRole("checkbox", { name: `Select deleted model ${kept}`, exact: true })
        .locator("..")
        .getByRole("button", { name: "Delete", exact: true })
        .click();
      await page.getByRole("button", { name: "Delete forever" }).click();
      await expect(page.getByText(kept, { exact: true })).toHaveCount(0);
    });
    await ingestModelFixture(page, later, "gcode");
    workflow.fact("models after the loss", await names());
    expect(await names()).not.toContain(kept);
    expect(await names()).toContain(later);

    await workflow.step(page, "Restore the backup", async () => {
      await openBackups(page);
      await restoreFromSettings(page, backup);
      await expect(page.getByLabel("Username")).toBeVisible();
    });
    await workflow.step(page, "Sign in again and see the Model", async () => {
      await workflow.enter(page, workflow.admin);
      workflow.fact("models after the restore", await names());
      await page.goto("/?type=all");
      await expect(modelCard(page, kept)).toBeVisible();
      await expect(modelCard(page, later)).toHaveCount(0);
    });
    expect(await names()).toContain(kept);
    expect(await names()).not.toContain(later);

    await workflow.step(page, "Read the restored file", async () => {
      await openModelPage(page, kept);
      const id = Number(new URL(page.url()).pathname.split("/").at(-1));
      const [file] = (await workflow.read(page, `models/${id}`)).files;
      const download = await page.request.get(`/api/v1/files/${file.id}/download`);
      const [expected, found] = [
        sha256(Buffer.from(gcodeFor(kept))),
        sha256(await download.body()),
      ];
      workflow.fact("restored file", { expected, found });
      expect(found).toBe(expected);
      await expect(page.getByRole("tab", { name: /^Print/ })).toBeVisible();
    });
  });
});
