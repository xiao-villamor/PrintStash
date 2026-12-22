import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { join, relative } from "node:path";
import type { DerivativeRead, FileRead, ModelRead } from "@/types";
import { expect, test, type Page } from "../helpers";
import { settleLibraryRead } from "../../e2e/_library";
import { addRevision } from "../library-inspector";
import {
  backupFromAccepted,
  collapseNavigationSidebar,
  gcodeFor,
  modelCard,
  openModelPage,
  uploadGcodeModel,
} from "../util";
import type { Installation } from "../harness/installation";
import type { Archive } from "./archive";

export type Library = {
  name: string;
  modelId: number;
  description: string;
  artifacts: { id: number; label: string | null; bytes: Buffer }[];
};

async function readModel(page: Page, id: number): Promise<ModelRead> {
  const response = await page.request.get(`/api/v1/models/${id}`);
  expect(response.status()).toBe(200);
  return response.json();
}

async function artifactBytes(page: Page, id: number): Promise<Buffer> {
  const response = await page.request.get(`/api/v1/files/${id}/download`);
  expect(response.status()).toBe(200);
  return response.body();
}

/** Build a described Model with two G-code Revisions the way an operator does. */
export async function createLibrary(page: Page, name: string): Promise<Library> {
  await uploadGcodeModel(page, name);
  await openModelPage(page, name);
  await collapseNavigationSidebar(page);
  const modelId = Number(new URL(page.url()).pathname.split("/").at(-1));
  const description = `Assembly notes for ${name}`;
  await page
    .getByRole("region", { name: "Model details", exact: true })
    .getByRole("button", { name: "Add description", exact: true })
    .click();
  const editor = page.getByRole("dialog", { name: "Add description" });
  await editor.getByRole("textbox", { name: "Description", exact: true }).fill(description);
  await editor.getByRole("button", { name: "Save changes", exact: true }).click();
  await expect(editor).toBeHidden();
  const label = "Stronger walls";
  const buffer = Buffer.from(gcodeFor(`${name}-stronger`));
  const revision = await addRevision(
    page,
    modelId,
    { name: `${name}-stronger.gcode`, mimeType: "text/plain", buffer },
    { revision_label: label },
  );
  const { files } = await readModel(page, modelId);
  const first = files.find(({ id }: FileRead) => id !== revision.id);
  if (!first) throw new Error("Missing the first Revision");
  return {
    name,
    modelId,
    description,
    artifacts: [
      { id: first.id, label: null, bytes: Buffer.from(gcodeFor(name)) },
      { id: revision.id, label, bytes: buffer },
    ],
  };
}

/** Read the whole Library back from the screen, the API and the stored bytes. */
export async function expectLibrary(page: Page, library: Library): Promise<void> {
  await page.goto("/");
  await collapseNavigationSidebar(page);
  await settleLibraryRead(page, modelCard(page, library.name).first());
  await expect(page.getByRole("main").getByRole("article")).toHaveCount(1);
  await openModelPage(page, library.name);
  await page.reload();
  await expect(page.getByRole("heading", { name: library.name, exact: true })).toBeVisible();
  await expect(page.getByText(library.description, { exact: true })).toBeVisible();
  await page.getByRole("tab", { name: /^Print(?: \d+)?$/ }).click();
  const revisions = page.getByRole("list", { name: "Revisions", exact: true });
  await expect(revisions.getByRole("listitem")).toHaveCount(library.artifacts.length);
  for (const { label } of library.artifacts)
    if (label) await expect(revisions.getByText(label)).toBeVisible();

  const model = await readModel(page, library.modelId);
  expect(model).toMatchObject({ name: library.name, description: library.description });
  expect(model.files.map(({ id, revision_label }) => ({ id, label: revision_label }))).toEqual(
    expect.arrayContaining(library.artifacts.map(({ id, label }) => ({ id, label }))),
  );
  for (const { id, bytes } of library.artifacts)
    expect((await artifactBytes(page, id)).equals(bytes)).toBe(true);
}

export async function openBackups(page: Page): Promise<void> {
  await page.goto("/settings?section=backup");
  await expect(page.getByRole("button", { name: "Backup now" })).toBeEnabled();
  await collapseNavigationSidebar(page);
}

const backupRow = (page: Page, backupId: string) =>
  page
    .locator("div.grid")
    .filter({ has: page.getByText(backupId, { exact: true }) })
    .last();

/** Create a backup in Settings and take the archive away through the browser. */
export async function downloadNewBackup(page: Page): Promise<Archive> {
  await openBackups(page);
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/backups") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Backup now" }).click();
  const { backup_id, archive_sha256 } = await backupFromAccepted(page, await created);
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    backupRow(page, backup_id).getByRole("button", { name: "Download", exact: true }).click(),
  ]);
  const bytes = await readFile(await download.path());
  expect(createHash("sha256").update(bytes).digest("hex")).toBe(archive_sha256);
  return { name: download.suggestedFilename(), bytes };
}

/** Choose an archive in Settings and return the server's answer to the upload. */
export async function uploadBackup(page: Page, archive: Archive) {
  await openBackups(page);
  const answered = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/backups/upload"),
  );
  await page.getByLabel("Upload backup archive", { exact: true }).setInputFiles({
    name: archive.name,
    mimeType: "application/gzip",
    buffer: archive.bytes,
  });
  return answered;
}

const RESTORE_TIMEOUT_MS = 60_000;

export async function restoreFromSettings(page: Page, backupId: string): Promise<void> {
  const restored = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === `/api/v1/backups/${backupId}/restore` &&
      response.request().method() === "POST",
    { timeout: RESTORE_TIMEOUT_MS },
  );
  const requested = performance.now();
  await backupRow(page, backupId).getByRole("button", { name: "Restore", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Restore backup?" })
    .getByRole("button", { name: "Restore", exact: true })
    .click();
  const response = await restored;
  expect(response.status(), await response.text()).toBe(200);
  const description = String(Math.round(performance.now() - requested));
  test.info().annotations.push({ type: "restore (ms)", description });
}

async function settleDerivatives(page: Page, fileId: number): Promise<void> {
  await expect
    .poll(
      async () => {
        const response = await page.request.get(`/api/v1/files/${fileId}/derivatives`);
        const derivatives: DerivativeRead[] = await response.json();
        return derivatives.filter(({ state }) => ["pending", "queued", "running"].includes(state));
      },
      { timeout: 45_000 },
    )
    .toEqual([]);
}

function storedFiles({ dataRoot }: Installation) {
  return ["backups", "files", "staging", "thumbs"]
    .flatMap((directory) =>
      readdirSync(join(dataRoot, directory), { recursive: true, withFileTypes: true }),
    )
    .filter((entry) => !entry.isDirectory())
    .map((entry) => {
      const path = join(entry.parentPath, entry.name);
      const bytes = readFileSync(path);
      const sha256 = createHash("sha256").update(bytes).digest("hex");
      return { path: relative(dataRoot, path), size: bytes.length, sha256 };
    })
    .sort((a, b) => a.path.localeCompare(b.path));
}

/** What an operator can lose or gain by uploading an archive. */
export async function observeInstallation(page: Page, installation: Installation) {
  const read = async (path: string) => {
    const response = await page.request.get(`/api/v1/${path}`);
    expect(response.status(), path).toBe(200);
    return response.json();
  };
  const models: ModelRead[] = await Promise.all(
    (await read("models")).map(({ id }: { id: number }) => readModel(page, id)),
  );
  for (const { files } of models) for (const { id } of files) await settleDerivatives(page, id);
  const audit: { action: string }[] = await read("admin/audit?resource=backup");
  return {
    models: await Promise.all(
      models.map(async ({ id, name, description, files }) => ({
        id,
        name,
        description,
        artifacts: await Promise.all(
          files.map(async (file) => ({
            id: file.id,
            bytes: (await artifactBytes(page, file.id)).toString(),
          })),
        ),
      })),
    ),
    stored: storedFiles(installation),
    listed: await read("backups"),
    owned: await read("backups/sources"),
    adoptable: await read("backups/unowned-local"),
    acceptedUploads: audit.filter(({ action }) => action === "backup.upload").length,
  };
}
