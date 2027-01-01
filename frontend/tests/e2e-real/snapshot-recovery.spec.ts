/**
 * An incremental backup must return a purged Model, bytes included, from an older snapshot.
 *
 * Drives the operator UI against a real Rustic repository on the backend's own disk. The
 * second snapshot is taken after the Model is purged, so restoring the newest one, or
 * restoring nothing, cannot pass. Needs a supported `rustic` on the backend's PATH.
 */
import type { Page } from "@playwright/test";
import { expect, test } from "./helpers";
import {
  clickModelAction,
  collapseNavigationSidebar,
  completedJob,
  gcodeFor,
  openModelPage,
  signInAfterRestore,
  uploadGcodeModel,
} from "./util";

const SNAPSHOTS = "/api/v1/snapshots";
const JOB_TIMEOUT = 120_000;

const posted = (page: Page, path: RegExp) =>
  page.waitForResponse(
    (response) =>
      path.test(new URL(response.url()).pathname) && response.request().method() === "POST",
  );

const prepareButtons = (page: Page) =>
  page
    .getByRole("table", { name: "Snapshots", exact: true })
    .getByRole("button", { name: "Prepare restore", exact: true });

async function createSnapshot(page: Page, expected: number): Promise<void> {
  const create = page.getByRole("button", { name: "Create snapshot", exact: true });
  await expect(create).toBeEnabled({ timeout: JOB_TIMEOUT });
  const accepted = posted(page, /\/repositories\/[^/]+\/create$/);
  await create.click();
  await completedJob(page, await accepted);
  await expect(prepareButtons(page)).toHaveCount(expected, { timeout: JOB_TIMEOUT });
}

async function purgeModel(page: Page, name: string): Promise<void> {
  await page.goto("/");
  await openModelPage(page, name);
  await clickModelAction(page, "Delete model");
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await page.goto("/settings?section=trash");
  await expect(page.getByRole("region", { name: "Deleted items" }).getByText(name)).toBeVisible();
  await page.getByRole("checkbox", { name: `Select deleted model ${name}`, exact: true }).click();
  await page.getByRole("button", { name: "Delete selected", exact: true }).click();
  await page.getByRole("button", { name: "Delete forever" }).click();
  await expect(page.getByText(name)).toHaveCount(0);
}

test.describe("snapshot recovery", { tag: "@pr-smoke" }, () => {
  test("restores a purged model from the older of two snapshots", async ({ page }) => {
    test.setTimeout(6 * JOB_TIMEOUT);
    const name = `e2e-snapshot-recovery-${Date.now()}`;
    const folder = `e2e-${Date.now()}`;
    const expectedBytes = Buffer.from(gcodeFor(name));

    await uploadGcodeModel(page, name);
    const listing: { id: number; name: string }[] = await (
      await page.request.get("/api/v1/models")
    ).json();
    const modelId = listing.find((item) => item.name === name)?.id;
    expect(modelId).toBeDefined();

    await page.goto("/settings?section=backup");
    await page.getByRole("button", { name: "Create repository", exact: true }).click();
    const form = page.getByRole("dialog", { name: "Create a repository" });
    await form.getByLabel("Name", { exact: true }).fill(name);
    await form.getByLabel("Folder name").fill(folder);
    await form.getByRole("checkbox", { name: "I saved this password somewhere else" }).click();
    const enrolled = posted(page, /\/snapshots\/repositories$/);
    await form.getByRole("button", { name: "Create repository", exact: true }).click();
    await completedJob(page, await enrolled);
    await expect(form).toHaveCount(0);

    await createSnapshot(page, 1);
    await purgeModel(page, name);
    expect((await page.request.get(`/api/v1/models/${modelId}`)).status()).toBe(404);
    await page.goto("/settings?section=backup");
    await createSnapshot(page, 2);
    await page.reload();
    await collapseNavigationSidebar(page);
    await expect(prepareButtons(page)).toHaveCount(2);
    const entries = page.getByRole("table", { name: "Snapshots", exact: true });
    const check = posted(page, /\/repositories\/[^/]+\/verify$/);
    await entries
      .getByRole("button", { name: /^More actions for/ })
      .first()
      .click();
    await page.getByRole("menuitem", { name: "Check this snapshot" }).click();
    await completedJob(page, await check);
    await expect(entries.getByText(/^Checked /)).toBeVisible({ timeout: JOB_TIMEOUT });
    const review = page.getByRole("button", { name: "Review…", exact: true });
    await review.scrollIntoViewIfNeeded();
    await review.click();
    const policy = page.getByRole("dialog", { name: /Clean up/ });
    await policy.getByRole("button", { name: "Create preview" }).click();
    await expect(policy.getByText("No snapshots to remove with these limits.")).toBeVisible({
      timeout: JOB_TIMEOUT,
    });
    await policy.getByRole("button", { name: "Close", exact: true }).last().click();
    await expect(prepareButtons(page)).toHaveCount(2);

    await prepareButtons(page).last().click();
    const question = page.getByRole("dialog", { name: "Restore this snapshot?" });
    await expect(question).toBeVisible({ timeout: JOB_TIMEOUT });
    expect((await page.request.get(`/api/v1/models/${modelId}`)).status()).toBe(404);
    await page.reload();
    await page
      .getByRole("list", { name: "Ready to restore" })
      .getByRole("button", { name: "Restore", exact: true })
      .click();
    await expect(question).toBeVisible();
    const restored = posted(page, /\/exports\/[^/]+\/restore$/);
    await question.getByRole("button", { name: "Restore", exact: true }).click();
    expect((await restored).status()).toBe(200);
    await signInAfterRestore(page);

    await expect
      .poll(async () => (await page.request.get(`/api/v1/models/${modelId}`)).status())
      .toBe(200);
    const detail: { name: string; files: { id: number }[] } = await (
      await page.request.get(`/api/v1/models/${modelId}`)
    ).json();
    expect(detail.name).toBe(name);
    expect(detail.files).toHaveLength(1);
    const download = await page.request.get(`/api/v1/files/${detail.files[0].id}/download`);
    expect(await download.body()).toEqual(expectedBytes);

    await page.goto("/settings?section=backup");
    const repository = page.getByRole("row", { name, exact: true });
    await expect(repository.getByText("Read only", { exact: true })).toBeVisible();
    const refreshed = posted(page, /\/repositories\/[^/]+\/refresh$/);
    await page.getByRole("button", { name: "Look for snapshots", exact: true }).click();
    await completedJob(page, await refreshed);
    await expect(prepareButtons(page)).toHaveCount(2, { timeout: JOB_TIMEOUT });

    const disconnect = page.getByRole("menuitem", { name: "Disconnect", exact: true });
    await page.getByRole("button", { name: `More actions for ${name}`, exact: true }).click();
    await disconnect.click();
    await page
      .getByRole("dialog", { name: `Disconnect ${name}?` })
      .getByRole("button", { name: "Disconnect", exact: true })
      .click();
    await expect(repository).toHaveCount(0);
    const { repositories } = await (await page.request.get(SNAPSHOTS)).json();
    expect(repositories).toEqual([]);
    expect((await page.request.delete(`/api/v1/models/${modelId}`)).status()).toBe(204);
    expect((await page.request.delete(`/api/v1/models/${modelId}/purge`)).status()).toBe(200);
  });
});
