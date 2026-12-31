/**
 * External roots are deliberately opt-in for real-browser coverage.
 *
 * Set PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT to an existing directory shared by the
 * browser test process and the backend process. Each test creates a separate
 * child root under that test-owned directory, leaving the supplied parent
 * untouched. The contracts verify scanned-file preview/download, exact mounted
 * names through upload, and that a mounted source stays read-only until
 * write-back is switched on explicitly.
 * Without the environment path the suite reports them as skipped rather than
 * treating an arbitrary directory as safe.
 */
import { access, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";

import { test, expect } from "./helpers";

const externalRoot = process.env.PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT;
const markerName = ".printstash-external-root.json";

test.describe("library source configuration", () => {
  test("revises a conflicting source activation in the browser", async ({ page }) => {
    const originalResponse = await page.request.get("/api/v1/config");
    expect(originalResponse.ok()).toBeTruthy();
    const original = await originalResponse.json();
    try {
      expect(
        (
          await page.request.put("/api/v1/config", { data: { external_libraries_enabled: false } })
        ).ok(),
      ).toBeTruthy();
      await page.goto("/settings?section=libraries");
      const toggle = page.getByRole("switch", { name: "Library sources enabled" });
      await expect(toggle).toHaveAttribute("aria-checked", "false");
      expect(
        (
          await page.request.put("/api/v1/config", {
            data: { currency: original.currency === "EUR" ? "USD" : "EUR" },
          })
        ).ok(),
      ).toBeTruthy();
      const [conflict] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
        ),
        toggle.click(),
      ]);
      expect(conflict.status()).toBe(412);
      await expect(toggle).toBeDisabled();
      await page.getByRole("button", { name: "Review latest version" }).click();
      const [accepted] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().includes("/api/v1/config") && r.request().method() === "PUT",
        ),
        page.getByRole("button", { name: "Save my draft against this version" }).click(),
      ]);
      expect(accepted.status()).toBe(200);
      await expect(toggle).toHaveAttribute("aria-checked", "true");
    } finally {
      expect(
        (
          await page.request.put("/api/v1/config", {
            data: {
              external_libraries_enabled: original.external_libraries_enabled,
              currency: original.currency,
            },
          })
        ).ok(),
      ).toBeTruthy();
    }
  });
});

test.describe("mounted library source root recovery", () => {
  test("preserves mounted names through upload", async ({ page }) => {
    if (!externalRoot) {
      test.skip(
        true,
        "Issue #237: Set PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT to an existing test-owned directory to run this contract. https://github.com/xiao-villamor/PrintStash/issues/237",
      );
      return;
    }
    const stamp = Date.now();
    const name = `e2e-exact-names-${stamp}`;
    const parentName = `Testing ${stamp}`;
    const childName = `My Parts ${stamp}`;
    const sourceName = `Upper Case ${stamp}`;
    const uploadName = `New Part ${stamp}`;
    const root = path.join(externalRoot, name);
    const sourceFolder = path.join(root, parentName, childName);
    let libraryId: number | null = null;

    await mkdir(sourceFolder, { recursive: true });
    await writeFile(
      path.join(sourceFolder, `${sourceName}.gcode`),
      `; source ${sourceName}\nG28\n`,
    );
    try {
      expect(
        (
          await page.request.put("/api/v1/config", { data: { external_libraries_enabled: true } })
        ).ok(),
      ).toBe(true);
      const created = await page.request.post("/api/v1/libraries", {
        data: { name, root_path: root, scan_schedule: "", watch_mode: "off" },
      });
      expect(created.status()).toBe(201);
      const createdSource = await created.json();
      libraryId = Number(createdSource.id);
      // Uploading into the folder needs write-back; a new source is read-only.
      const writeback = await page.request.post(`/api/v1/libraries/${libraryId}/root/enroll`, {
        data: { confirm_root_path: createdSource.root_path },
      });
      expect(writeback.ok()).toBe(true);
      expect((await page.request.post(`/api/v1/libraries/${libraryId}/scan`)).status()).toBe(202);

      let collectionPath = "";
      await expect
        .poll(
          async () => {
            const models = await (await page.request.get(`/api/v1/models?q=${sourceName}`)).json();
            if (!models.some((model: { name: string }) => model.name === sourceName)) return false;
            const collections = await (await page.request.get("/api/v1/collections")).json();
            const child = collections.find((item: { name: string }) => item.name === childName);
            collectionPath = child?.path ?? "";
            return !!collectionPath;
          },
          { timeout: 60_000 },
        )
        .toBe(true);

      await page.goto(`/?c=${encodeURIComponent(collectionPath)}`);
      const title = page.getByRole("heading", { name: sourceName });
      await expect(title).toBeVisible({ timeout: 30_000 });
      await expect(title).toHaveCSS("text-transform", "none");
      await expect(
        page.getByRole("navigation", { name: "Breadcrumbs" }).getByRole("button", {
          name: parentName,
          exact: true,
        }),
      ).toBeVisible();
      await expect(page.getByRole("heading", { name: childName, exact: true })).toBeVisible();

      await page.getByRole("button", { name: "Upload", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Upload model" });
      await expect(dialog.getByRole("button", { name: "Collection", exact: true })).toHaveText(
        `${parentName}/${childName}`,
      );
      await dialog.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
        name: `${uploadName}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(`; uploaded ${uploadName}\nG28\n`),
      });
      await dialog.getByRole("textbox", { name: "Model name", exact: true }).fill(uploadName);
      await dialog.getByRole("combobox", { name: "Store in" }).selectOption(String(libraryId));
      await dialog.getByRole("button", { name: /^Upload\b/ }).click();
      await expect(dialog).toHaveCount(0);

      await expect
        .poll(async () => {
          try {
            await access(path.join(sourceFolder, `${uploadName}.gcode`));
            return true;
          } catch {
            return false;
          }
        })
        .toBe(true);
      await expect(access(path.join(root, parentName.toLowerCase()))).rejects.toThrow();
    } finally {
      try {
        if (libraryId !== null) await page.request.delete(`/api/v1/libraries/${libraryId}`);
      } finally {
        await rm(root, { recursive: true, force: true });
        await page.request.put("/api/v1/config", { data: { external_libraries_enabled: false } });
      }
    }
  });

  test("serves a scanned mounted STL in the browser without a storage connection", async ({
    page,
  }) => {
    if (!externalRoot) {
      test.skip(
        true,
        "Set PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT to an existing test-owned directory to run this contract.",
      );
      return;
    }
    const name = `e2e-mounted-preview-${Date.now()}`;
    const root = path.join(externalRoot, name);
    const source = path.join(root, `${name}.stl`);
    const original = Buffer.from(
      [
        `solid ${name}`,
        "facet normal 0 0 1",
        " outer loop",
        "  vertex 0 0 0",
        "  vertex 40 0 0",
        "  vertex 0 25 0",
        " endloop",
        "endfacet",
        `endsolid ${name}`,
      ].join("\n"),
    );
    let libraryId: number | null = null;

    await mkdir(root);
    await writeFile(source, original);
    try {
      expect(
        (
          await page.request.put("/api/v1/config", { data: { external_libraries_enabled: true } })
        ).ok(),
      ).toBe(true);
      const create = await page.request.post("/api/v1/libraries", {
        data: { name, root_path: root, scan_schedule: "", watch_mode: "off" },
      });
      expect(create.status()).toBe(201);
      const created = await create.json();
      libraryId = Number(created.id);
      expect(created.connection_id).toBeNull();

      const scan = await page.request.post(`/api/v1/libraries/${libraryId}/scan`);
      expect(scan.status()).toBe(202);
      let modelId = 0;
      await expect
        .poll(
          async () => {
            const response = await page.request.get(`/api/v1/models?q=${name}`);
            if (!response.ok()) return false;
            const models = await response.json();
            modelId = Number(
              models.find((model: { name: string }) => model.name === name)?.id ?? 0,
            );
            return modelId > 0;
          },
          { timeout: 60_000 },
        )
        .toBe(true);
      const detail = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
      const file = detail.files.find(
        (item: { original_filename: string }) => item.original_filename === `${name}.stl`,
      );
      expect(file).toBeDefined();
      expect(file.is_external).toBe(true);

      const preview = page.waitForResponse((response) =>
        response.url().endsWith(`/api/v1/files/${file.id}/stl`),
      );
      await page.goto(`/models/${modelId}`);
      await expect(page.getByRole("heading", { name })).toBeVisible();
      expect((await preview).status()).toBe(200);
      await expect(page.getByRole("button", { name: "Screenshot" })).toBeEnabled();

      await page.getByRole("tab", { name: /^Files\b/ }).click();
      const sourceFile = page.getByRole("article", { name: `${name}.stl`, exact: true });
      const [download] = await Promise.all([
        page.waitForEvent("download"),
        sourceFile.getByRole("button", { name: "Download", exact: true }).click(),
      ]);
      expect(download.suggestedFilename()).toBe(`${name}.stl`);
      const chunks: Buffer[] = [];
      for await (const chunk of (await download.createReadStream())!)
        chunks.push(Buffer.from(chunk));
      expect(Buffer.concat(chunks)).toEqual(original);
    } finally {
      try {
        if (libraryId !== null) await page.request.delete(`/api/v1/libraries/${libraryId}`);
      } finally {
        await rm(root, { recursive: true, force: true });
        await page.request.put("/api/v1/config", { data: { external_libraries_enabled: false } });
      }
    }
  });

  test("switches write-back on before an upload writes into the folder", async ({ page }) => {
    let sourceReads = 0;
    const enrollmentPosts: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (request.method() === "GET" && path === "/api/v1/libraries") sourceReads += 1;
      if (request.method() === "POST" && path.endsWith("/root/enroll")) enrollmentPosts.push(path);
    });

    if (!externalRoot) {
      test.skip(
        true,
        "Set PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT to an existing test-owned directory to run this contract.",
      );
      return;
    }
    const name = `e2e-external-${Date.now()}`;
    const root = path.join(externalRoot, name);
    const marker = path.join(root, markerName);
    let libraryId: number | null = null;

    await mkdir(root);
    try {
      const enable = await page.request.put("/api/v1/config", {
        data: { external_libraries_enabled: true },
      });
      expect(enable.ok()).toBe(true);

      const create = await page.request.post("/api/v1/libraries", {
        data: { name, root_path: root, scan_schedule: "", watch_mode: "off" },
      });
      expect(create.status()).toBe(201);
      const created = await create.json();
      libraryId = Number(created.id);
      // A new mounted source is read-only: adding it writes nothing.
      expect(created).toMatchObject({ writeback_enabled: false, binding_state: "bound" });
      await expect(access(marker)).rejects.toThrow();

      await page.goto("/settings?section=libraries");
      const writeback = page.getByRole("switch", { name: "Write-back" });
      await expect(writeback).not.toBeChecked();
      await writeback.click();
      const confirmation = page.getByRole("dialog", { name: "Switch write-back on?" });
      await expect(confirmation).toBeVisible();
      await expect(confirmation).toContainText(name);
      const initialSourceReads = sourceReads;
      await confirmation.getByRole("button", { name: "Switch write-back on" }).click();
      await expect(writeback).toBeChecked();
      expect(sourceReads).toBe(initialSourceReads);
      expect(enrollmentPosts).toEqual([`/api/v1/libraries/${libraryId}/root/enroll`]);
      await access(marker);

      await page.goto("/");
      await page.getByRole("button", { name: "Upload", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Upload model" });
      await dialog.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(`; external root test ${name}\nG28\n`),
      });
      await dialog.getByRole("textbox", { name: "Model name", exact: true }).fill(name);
      const destination = dialog.getByRole("combobox").filter({ hasText: "Vault storage" });
      await destination.selectOption(String(libraryId));
      await dialog.getByRole("button", { name: /upload to library/i }).click();
      await expect(dialog).toHaveCount(0);

      const written = path.join(root, `${name}.gcode`);
      await expect
        .poll(async () => {
          try {
            await access(written);
            return true;
          } catch {
            return false;
          }
        })
        .toBe(true);
    } finally {
      try {
        if (libraryId !== null) await page.request.delete(`/api/v1/libraries/${libraryId}`);
      } finally {
        await rm(root, { recursive: true, force: true });
        await page.request.put("/api/v1/config", {
          data: { external_libraries_enabled: false },
        });
      }
    }
  });
});

test.describe("source conditional editing", () => {
  test("resolves competing source editors", async ({ page, context }) => {
    const stamp = `source-edit-${Date.now()}`;
    await page.goto("/settings?section=libraries");
    const config = await (await page.request.get("/api/v1/config")).json();
    expect(
      (
        await page.request.put("/api/v1/config", { data: { external_libraries_enabled: true } })
      ).ok(),
    ).toBe(true);
    const connectionResponse = await page.request.post("/api/v1/storage-connections", {
      data: {
        name: stamp,
        kind: "s3",
        purpose: "library",
        configuration: { bucket: "unused-source-edit-bucket" },
        secrets: { access_key: "FakeSourceEditAccess", secret_key: "FakeSourceEditSecret" },
      },
    });
    expect(connectionResponse.status()).toBe(201);
    const connection = await connectionResponse.json();
    const created = await page.request.post("/api/v1/libraries", {
      data: {
        name: stamp,
        source_kind: "s3",
        connection_id: connection.id,
        source_prefix: "models",
        scan_schedule: "",
      },
    });
    expect(created.status()).toBe(201);
    const source = await created.json();
    const second = await context.newPage();
    const release = Promise.withResolvers<void>();
    try {
      await page.goto("/settings?section=libraries");
      await second.goto("/settings?section=libraries");
      const endpoint = `/api/v1/libraries/${source.id}`;
      const held = Promise.withResolvers<void>();
      await second.route(`**${endpoint}`, async (route) => {
        if (route.request().method() === "PATCH") {
          held.resolve();
          await release.promise;
        }
        await route.continue();
      });
      const conflict = second.waitForResponse(
        (response) => response.url().endsWith(endpoint) && response.request().method() === "PATCH",
      );
      await second.getByRole("switch", { name: "Auto-scan enabled" }).click();
      await held.promise;
      const accepted = page.waitForResponse(
        (response) => response.url().endsWith(endpoint) && response.request().method() === "PATCH",
      );
      await page.getByLabel(`Scan schedule ${stamp}`, { exact: true }).selectOption("0 0 * * *");
      expect((await accepted).status()).toBe(200);
      release.resolve();
      expect((await conflict).status()).toBe(412);
      await expect(second.getByRole("switch", { name: "Auto-scan enabled" })).not.toBeChecked();
      await expect(second.getByRole("switch", { name: "Auto-scan enabled" })).toBeDisabled();
      await second.getByRole("button", { name: "Review current values" }).click();
      await expect(
        second.getByRole("region", { name: "Latest saved version" }).getByText("Daily (midnight)"),
      ).toBeVisible();
      const revised = second.waitForResponse(
        (response) => response.url().endsWith(endpoint) && response.request().method() === "PATCH",
      );
      await second.getByRole("button", { name: "Save revised changes" }).click();
      expect((await revised).status()).toBe(200);
      await expect(second.getByLabel(`Scan schedule ${stamp}`, { exact: true })).toHaveValue(
        "0 0 * * *",
      );
      await expect(second.getByRole("switch", { name: "Auto-scan enabled" })).not.toBeChecked();
    } finally {
      release.resolve();
      await second.close();
      await page.request.delete(`/api/v1/libraries/${source.id}`);
      await page.request.delete(`/api/v1/storage-connections/${connection.id}`);
      await page.request.put("/api/v1/config", {
        data: { external_libraries_enabled: config.external_libraries_enabled },
      });
    }
  });
});

test.describe("mounted library source archives", () => {
  test("lists a folder's archive files for download", async ({ page }) => {
    if (!externalRoot) {
      test.skip(
        true,
        "Issue #237: Set PLAYWRIGHT_EXTERNAL_LIBRARY_ROOT to an existing test-owned directory to run this contract. https://github.com/xiao-villamor/PrintStash/issues/237",
      );
      return;
    }
    const stamp = Date.now();
    const name = `e2e-archives-${stamp}`;
    const folderName = `Kits ${stamp}`;
    const root = path.join(externalRoot, name);
    const archiveBytes = Buffer.from(`PK archive ${stamp}`);
    let libraryId: number | null = null;

    await mkdir(path.join(root, folderName), { recursive: true });
    await writeFile(path.join(root, folderName, "Sub-archive.zip"), archiveBytes);
    await writeFile(path.join(root, folderName, "part.gcode"), `; part ${stamp}\nG28\n`);
    try {
      expect(
        (
          await page.request.put("/api/v1/config", { data: { external_libraries_enabled: true } })
        ).ok(),
      ).toBe(true);
      const created = await page.request.post("/api/v1/libraries", {
        data: { name, root_path: root, scan_schedule: "", watch_mode: "off" },
      });
      expect(created.status()).toBe(201);
      libraryId = Number((await created.json()).id);

      await page.goto("/settings?section=libraries");
      const row = page.getByRole("listitem").filter({ hasText: name });
      await row.getByRole("button", { name: "Edit source" }).click();
      const dialog = page.getByRole("dialog", { name: "Edit source" });
      await dialog.getByRole("combobox", { name: "Archive files" }).selectOption("list");
      await dialog.getByRole("button", { name: "Save changes" }).click();
      await expect(row.getByText(/Lists archives/)).toBeVisible();

      let collectionPath = "";
      await expect
        .poll(
          async () => {
            const collections = await (await page.request.get("/api/v1/collections")).json();
            const folder = collections.find((item: { name: string }) => item.name === folderName);
            if (!folder) return 0;
            collectionPath = folder.path;
            const listed = await (
              await page.request.get(`/api/v1/source-archives?collection_id=${folder.id}`)
            ).json();
            return listed.total;
          },
          { timeout: 60_000 },
        )
        .toBe(1);

      await page.goto(`/?c=${encodeURIComponent(collectionPath)}`);
      const archives = page.getByRole("region", { name: "Archives" });
      await expect(archives.getByText("Sub-archive.zip")).toBeVisible({ timeout: 30_000 });
      const [download] = await Promise.all([
        page.waitForEvent("download"),
        archives.getByRole("button", { name: "Download Sub-archive.zip" }).click(),
      ]);
      expect(download.suggestedFilename()).toBe("Sub-archive.zip");
      const saved = await download.path();
      if (saved === null) throw new Error("The archive download did not finish");
      expect(await readFile(saved)).toEqual(archiveBytes);
    } finally {
      try {
        if (libraryId !== null) await page.request.delete(`/api/v1/libraries/${libraryId}`);
      } finally {
        await rm(root, { recursive: true, force: true });
        await page.request.put("/api/v1/config", { data: { external_libraries_enabled: false } });
      }
    }
  });
});
