/**
 * Getting files into the library through the browser.
 *
 * Seven shapes that fail differently: an asymmetric model whose viewer capture must be
 * real, a mesh-only model (the mesh must land as the source), a BGCODE model (the binary
 * container must reach the existing metadata parser), a bulk upload (all jobs and
 * thumbnails must finish), a bulk upload of plain and binary G-codes (each its own Model), a bulk
 * upload whose connection drops (it waits and imports each file once), and an upload
 * into a chosen collection. The bulk case catches
 * a queue that reports success while a render is still missing.
 */
import { test, expect } from "./helpers";
import type { ModelListItem, ModelRead } from "@/types";
import { selectModelDetailTab } from "../model-detail-navigation";
import {
  openModelPage,
  bgcodeFor,
  createCollectionViaVault,
  gcodeFor,
  modelCard,
  selectUploadCollection,
  stlFor,
  uploadModel,
} from "./util";

test.describe("uploads", () => {
  test("recovers remote Job state after missed events", async ({ page }) => {
    const name = `e2e-job-reconnect-${Date.now()}`;
    let disconnected = true;
    let connections = 0;
    const closeConnections: Array<() => Promise<void>> = [];
    await page.routeWebSocket("**/api/v1/events/ws?*", (socket) => {
      connections += 1;
      const server = socket.connectToServer();
      server.onMessage((message) => {
        if (!disconnected) socket.send(message);
      });
      closeConnections.push(async () => {
        await socket.close({ code: 1001, reason: "Simulated connection loss" });
        await server.close({ code: 1001, reason: "Simulated connection loss" });
      });
    });
    await page.route(/\/api\/v1\/jobs(?:\?.*)?$/, (route) =>
      disconnected ? route.abort("internetdisconnected") : route.continue(),
    );
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog
      .locator('input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]')
      .setInputFiles({
        name: `${name}.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(stlFor(name)),
      });
    await page.getByRole("textbox", { name: "Model name", exact: true }).fill(name);
    const accepted = page.waitForResponse((response) =>
      /\/artifact-uploads\/[^/]+\/finalize$/.test(response.url()),
    );
    await page.getByRole("button", { name: /upload to library/i }).click();
    const upload = await (await accepted).json();
    expect(upload.job_id).toBeTruthy();
    await expect(async () => {
      const response = await page.request.get(`/api/v1/jobs/${upload.job_id}`);
      expect(response.ok()).toBe(true);
      expect((await response.json()).state).toBe("completed");
    }).toPass({ timeout: 60_000 });
    await page.getByRole("button", { name: "Notifications" }).click();
    const task = page.getByText(`Upload ${name}`, { exact: true }).locator("..");
    await expect(task.getByText("completed", { exact: true })).toHaveCount(0);
    const previousConnections = connections;

    disconnected = false;
    await Promise.all(closeConnections.map((close) => close()));

    await expect.poll(() => connections).toBeGreaterThan(previousConnections);
    await expect(task.getByText("completed", { exact: true })).toBeVisible();
    const completed = await (await page.request.get(`/api/v1/jobs/${upload.job_id}`)).json();
    expect(completed.model_id).toBeGreaterThan(0);
    expect((await page.request.delete(`/api/v1/models/${completed.model_id}`)).ok()).toBe(true);
  });

  test("discards ownerless legacy browser upload queues after a reload", async ({ page }) => {
    await page.goto("/");
    await page.addInitScript(() => {
      if (sessionStorage.getItem("legacy-upload-queue-seeded")) return;
      sessionStorage.setItem("legacy-upload-queue-seeded", "true");
      localStorage.removeItem("printstash:task-owner:v1");
      localStorage.setItem(
        "printstash:import-tasks:v1",
        JSON.stringify(
          ["holder.stl", "palette.stl"].map((filename, index) => ({
            id: `legacy-queued-upload-${index}`,
            title: `Upload ${filename}`,
            detail: "Queued",
            detailMessage: { key: "Queued" },
            status: "pending",
            progress: 0,
            expectedJobCount: 1,
            createdAt: 1781438400000,
            updatedAt: 1781438400000,
          })),
        ),
      );
    });

    const notifications = page.getByRole("dialog", { name: "Notifications" });
    for (let reload = 0; reload < 2; reload += 1) {
      await page.reload();
      await page.getByRole("button", { name: /^Notifications/ }).press("Enter");
      await expect(notifications).toBeVisible();
      await expect(notifications.getByText("Upload holder.stl", { exact: true })).toHaveCount(0);
      await expect(notifications.getByText("Upload palette.stl", { exact: true })).toHaveCount(0);

      const savedQueue = await page.evaluate(() =>
        localStorage.getItem("printstash:import-tasks:v1"),
      );
      expect(savedQueue ?? "").not.toContain("legacy-queued-upload-");
    }
  });

  test("@critical resumes a multipart upload after a browser reload", async ({ page }) => {
    const name = `e2e-resume-${Date.now()}`;
    const file = {
      name: `${name}.stl`,
      mimeType: "model/stl",
      // Keep the mesh valid while forcing two canonical 8 MiB API chunks.
      buffer: Buffer.concat([
        Buffer.from(
          `solid ${name}\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid ${name}\n`,
        ),
        Buffer.alloc(8 * 1024 * 1024, 0x20),
      ]),
    };
    let releaseSecondChunk!: () => void;
    const holdSecondChunk = new Promise<void>((resolve) => {
      releaseSecondChunk = resolve;
    });
    let observeSecondChunk!: () => void;
    const secondChunkSeen = new Promise<void>((resolve) => {
      observeSecondChunk = resolve;
    });
    const secondChunk = /\/api\/v1\/artifact-uploads\/[^/]+\/chunks\/1\?/;
    await page.route(secondChunk, async (route) => {
      observeSecondChunk();
      await holdSecondChunk;
      await route.abort("aborted");
    });

    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog
      .locator('input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]')
      .setInputFiles(file);
    await page.getByRole("textbox", { name: "Model name", exact: true }).fill(name);
    await page.getByRole("button", { name: /upload to library/i }).click();
    await expect(dialog).toHaveCount(0);
    await secondChunkSeen;

    await page.getByRole("button", { name: "Notifications" }).click();
    await page.getByRole("button", { name: "Pause upload" }).click();
    releaseSecondChunk();
    await expect(page.getByRole("button", { name: "Resume upload" })).toBeVisible();

    await page.unroute(secondChunk);
    await page.reload();
    await page.getByRole("button", { name: "Notifications" }).click();
    await page
      .getByText("Resume upload", { exact: true })
      .locator('input[type="file"]')
      .setInputFiles(file);

    const taskHeader = page.getByText(`Upload ${name}`, { exact: true }).locator("..");
    await expect(taskHeader.getByText("completed", { exact: true })).toBeVisible({
      timeout: 120_000,
    });
    await page.goto("/");
    await expect(modelCard(page, name)).toBeVisible({ timeout: 60_000 });
    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();
  });

  test("renders an asymmetric preview with a downloadable screenshot", async ({ page }) => {
    const name = `e2e-preview-${Date.now()}`;
    const facets = [
      [
        [0, 0, 0],
        [60, 0, 0],
        [0, 25, 0],
      ],
      [
        [0, 0, 0],
        [0, 25, 0],
        [8, 6, 75],
      ],
      [
        [0, 25, 0],
        [60, 0, 0],
        [8, 6, 75],
      ],
      [
        [60, 0, 0],
        [0, 0, 0],
        [8, 6, 75],
      ],
    ];
    const stl = [
      `solid ${name}`,
      ...facets.flatMap((vertices) => [
        "facet normal 0 0 1",
        " outer loop",
        ...vertices.map((vertex) => `  vertex ${vertex.join(" ")}`),
        " endloop",
        "endfacet",
      ]),
      `endsolid ${name}`,
    ].join("\n");

    await uploadModel(page, name, {
      mesh: true,
      gcode: false,
      meshFile: {
        name: `${name}.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(stl),
      },
    });

    await modelCard(page, name).scrollIntoViewIfNeeded();
    const preview = modelCard(page, name).getByRole("img", { name });
    // The thumbnail is derived after the upload commits; it arrives on the card
    // when its render runs, behind whatever the native lane is already doing.
    await expect
      .poll(() => preview.evaluate<number, HTMLImageElement>((node) => node.naturalWidth), {
        timeout: 60_000,
      })
      .toBeGreaterThan(0);
    await openModelPage(page, name);
    const screenshot = page.getByRole("button", { name: "Screenshot" });
    await expect(screenshot).toBeEnabled({ timeout: 60_000 });

    const [download] = await Promise.all([page.waitForEvent("download"), screenshot.click()]);
    expect(download.suggestedFilename()).toBe(`${name}.png`);
    const stream = await download.createReadStream();
    let bytes = 0;
    for await (const chunk of stream) bytes += chunk.length;
    expect(bytes).toBeGreaterThan(100);
  });

  test("@critical upload an STL mesh-only model; the mesh lands as the source", async ({
    page,
  }) => {
    const name = `e2e-stl-${Date.now()}`;
    await uploadModel(page, name, { mesh: true, gcode: false });

    // The renderer is NumPy/Pillow-only, so a real authenticated thumbnail must
    // load even in the headless CI image (no GL/display dependency).
    await expect(async () => {
      await page.goto("/");
      await modelCard(page, name).scrollIntoViewIfNeeded();
      const thumbnail = modelCard(page, name).getByRole("img", { name });
      await expect(thumbnail).toBeVisible({ timeout: 2_000 });
      expect(
        await thumbnail.evaluate((image: HTMLImageElement) => image.naturalWidth),
      ).toBeGreaterThan(0);
    }).toPass({ timeout: 60_000 });
    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await page.getByRole("tab", { name: /Files/ }).click();
    await expect(page.getByText(`${name}.stl`).first()).toBeVisible();
  });

  test("@critical upload a BGCODE model; its slicer metadata is available", async ({ page }) => {
    const name = `e2e-bgcode-${Date.now()}`;
    await uploadModel(page, name, {
      gcodeFile: {
        name: `${name}.bgcode`,
        mimeType: "application/octet-stream",
        buffer: bgcodeFor(name),
      },
    });

    await openModelPage(page, name);
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await expect(page.getByText("PETG", { exact: true }).first()).toBeVisible();
    await selectModelDetailTab(page, "Print settings");
    await expect(page.getByText(/PrusaSlicer/).first()).toBeVisible();
  });

  test("bulk upload waits for three terminal jobs and loads every WebP", async ({ page }) => {
    const collection = `e2e-bulk-${Date.now()}`;
    const names = [0, 1, 2].map((index) => `${collection}-part-${index}`);
    const thumbnailResponses: string[] = [];
    page.on("response", (response) => {
      if (
        response.url().includes("/thumbnail") &&
        response.headers()["content-type"]?.startsWith("image/webp")
      ) {
        thumbnailResponses.push(response.url());
      }
    });
    await createCollectionViaVault(page, collection);
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog.getByRole("tab", { name: "Bulk", exact: true }).click();
    const [chooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      dialog.getByRole("button", { name: "Choose files", exact: true }).click(),
    ]);
    await chooser.setFiles(
      names.map((name, index) => ({
        name: `${name}.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(
          `solid ${name}\nfacet normal 0 0 1\nouter loop\nvertex 0 0 ${index}\nvertex 1 0 ${index}\nvertex 0 1 ${index}\nendloop\nendfacet\nendsolid ${name}\n`,
        ),
      })),
    );
    await selectUploadCollection(page, dialog, collection);
    await dialog.getByRole("button", { name: "Upload 3 models" }).click();

    // Bulk owns a browser-local File queue until every item has been submitted.
    // Observe the common Task Center terminal state before navigating, so this
    // test verifies the complete queue instead of destroying its JS context.
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "Notifications" }).click();
    for (const name of names) {
      const taskHeader = page.getByText(`Upload ${name}.stl`, { exact: true }).locator("..");
      await expect(taskHeader).toBeVisible();
      await expect(taskHeader.getByText("completed", { exact: true })).toBeVisible({
        timeout: 120_000,
      });
    }

    await page.goto(`/?c=${encodeURIComponent(collection)}`);

    for (const name of names) {
      const card = modelCard(page, name);
      // Protected bytes are admitted near the viewport, including later rows.
      await card.scrollIntoViewIfNeeded();
      const image = card.getByRole("img", { name });
      await expect(image).toBeVisible({ timeout: 60_000 });
      await expect
        .poll(() => image.evaluate<number, HTMLImageElement>((node) => node.naturalWidth))
        .toBeGreaterThan(0);
    }
    expect(thumbnailResponses.length).toBeGreaterThanOrEqual(3);
  });

  test("bulk upload turns plain and binary G-codes into independent Models", async ({ page }) => {
    const collection = `e2e-gcodes-${Date.now()}`;
    const names = ["left", "middle", "right"].map((part) => `${collection}-${part}`);
    const [left, middle, right] = names;
    const files = [
      {
        name: `${left}.gcode`,
        mimeType: "text/x.gcode",
        buffer: Buffer.from(gcodeFor(left)),
      },
      {
        name: `${middle}.bgcode`,
        mimeType: "application/octet-stream",
        buffer: bgcodeFor(middle),
      },
      {
        name: `${right}.gcode`,
        mimeType: "text/x.gcode",
        buffer: Buffer.from(gcodeFor(right)),
      },
    ];
    await createCollectionViaVault(page, collection);
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog.getByRole("tab", { name: "Bulk", exact: true }).click();
    const [chooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      dialog.getByRole("button", { name: "Choose files", exact: true }).click(),
    ]);
    await chooser.setFiles(files);
    for (const { name } of files)
      await expect(dialog.getByRole("button", { name: `Remove ${name}` })).toBeVisible();
    await selectUploadCollection(page, dialog, collection);
    await dialog.getByRole("button", { name: "Upload 3 models" }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "Notifications" }).click();
    for (const { name } of files) {
      const task = page.getByText(`Upload ${name}`, { exact: true }).locator("..");
      await expect(task.getByText("completed", { exact: true })).toBeVisible({ timeout: 60_000 });
    }

    await page.goto(`/?c=${encodeURIComponent(collection)}`);
    for (const name of names) await expect(modelCard(page, name)).toHaveCount(1);
    const listed = await page.request.get("/api/v1/models", { params: { collection } });
    expect(listed.ok()).toBe(true);
    const models: ModelListItem[] = await listed.json();
    const stored = await Promise.all(
      models.map(async ({ id }) => {
        const detail: ModelRead = await (await page.request.get(`/api/v1/models/${id}`)).json();
        return [
          detail.name,
          detail.files.map(({ file_type, original_filename, metadata }) => [
            file_type,
            original_filename,
            metadata?.material_type ?? null,
          ]),
        ];
      }),
    );
    expect(stored.toSorted()).toEqual([
      [left, [["gcode", `${left}.gcode`, null]]],
      [middle, [["gcode", `${middle}.bgcode`, "PETG"]]],
      [right, [["gcode", `${right}.gcode`, null]]],
    ]);
  });

  test("a bulk upload imports every file once after a lost connection", async ({ page }) => {
    const collection = `e2e-offline-${Date.now()}`;
    const names = [0, 1, 2].map((index) => `${collection}-part-${index}`);
    await createCollectionViaVault(page, collection);
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog.getByRole("tab", { name: "Bulk", exact: true }).click();
    const [chooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      dialog.getByRole("button", { name: "Choose files", exact: true }).click(),
    ]);
    await chooser.setFiles(
      names.map((name) => ({
        name: `${name}.stl`,
        mimeType: "model/stl",
        buffer: Buffer.from(stlFor(name)),
      })),
    );
    await selectUploadCollection(page, dialog, collection);
    let sentParts = 0;
    await page.route(/\/artifact-uploads\/[^/]+\/chunks\/0\?/, async (route) => {
      sentParts += 1;
      if (sentParts !== 2) return route.continue();
      await page.context().setOffline(true);
      await route.abort("internetdisconnected");
    });
    await dialog.getByRole("button", { name: "Upload 3 models" }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "Notifications" }).click();
    const statusOf = (name: string) =>
      page.getByText(`Upload ${name}.stl`, { exact: true }).locator("..");
    await expect(statusOf(names[1]).getByText("Waiting", { exact: true })).toBeVisible();
    await expect(statusOf(names[2]).getByText("pending", { exact: true })).toBeVisible();

    await page.context().setOffline(false);

    for (const name of names)
      await expect(statusOf(name).getByText("completed", { exact: true })).toBeVisible({
        timeout: 60_000,
      });
    expect(sentParts, "one part per file and the lost one again").toBe(4);
    await page.goto(`/?c=${encodeURIComponent(collection)}`);
    for (const name of names) await expect(modelCard(page, name)).toHaveCount(1);
  });

  test("bulk DXF upload reaches a downloadable source without a drawing preview", async ({
    page,
  }) => {
    const name = `e2e-dxf-${Date.now()}`;
    await page.goto("/");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog.getByRole("tab", { name: "Bulk", exact: true }).click();
    await dialog.locator('input[type="file"][accept*=".dxf"]').setInputFiles({
      name: `${name}.dxf`,
      mimeType: "image/vnd.dxf",
      buffer: Buffer.from("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"),
    });
    await dialog.getByRole("button", { name: "Upload 1 model" }).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", { name: "Notifications" }).click();
    const task = page.getByText(`Upload ${name}.dxf`, { exact: true }).locator("..");
    await expect(task.getByText("completed", { exact: true })).toBeVisible({ timeout: 120_000 });

    await page.goto("/");
    await openModelPage(page, name);
    await expect(
      page.getByText("DXF preview is not supported yet.", { exact: false }),
    ).toBeVisible();
    await page.getByRole("tab", { name: /Files/ }).click();
    await expect(page.getByText(`${name}.dxf`)).toBeVisible();
  });

  test("@critical upload into a chosen collection", async ({ page }) => {
    const col = `e2e-upcol-${Date.now()}`;
    const name = `e2e-upmodel-${Date.now()}`;

    await createCollectionViaVault(page, col);

    // uploadModel with a collection waits inside that collection's view.
    await uploadModel(page, name, { collection: col });
    await expect(modelCard(page, name)).toBeVisible();
  });
});

test.describe("completed upload results", () => {
  test("reopens the deduplicated Model from a persisted upload result", async ({ page }) => {
    const name = `e2e-upload-result-${Date.now()}`;
    const requested = `${name}-different-name`;
    const file = { name: `${name}.stl`, mimeType: "model/stl", buffer: Buffer.from(stlFor(name)) };
    await uploadModel(page, name, { mesh: true, gcode: false, meshFile: file });
    await page.getByRole("button", { name: "Notifications" }).click();
    const first = page.getByText(`Upload ${name}`, { exact: true }).locator("..").locator("..");
    await expect(first.getByText("Created a new Model.", { exact: true })).toBeVisible();
    const href = await first
      .getByRole("link", { name: "Open Model", exact: true })
      .getAttribute("href");
    expect(href).toMatch(/^\/models\/\d+$/);
    const modelId = Number(href!.split("/").at(-1));
    await page.getByRole("button", { name: "Notifications" }).click();

    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload model" });
    await dialog
      .locator('input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]')
      .setInputFiles(file);
    await page.getByRole("textbox", { name: "Model name", exact: true }).fill(requested);
    const libraryModels = async () => {
      const response = await page.request.get("/api/v1/models");
      expect(response.ok()).toBe(true);
      const models: ModelListItem[] = await response.json();
      return models.map((model) => [model.id, model.name]);
    };
    const before = await libraryModels();
    expect(before).toContainEqual([modelId, name]);
    const uploads: string[] = [];
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        new URL(request.url()).pathname === "/api/v1/artifact-uploads"
      )
        uploads.push(request.url());
    });
    await page.getByRole("button", { name: /upload to library/i }).click();
    const review = page.getByRole("dialog", { name: "Already in your Library" });
    await expect(review.getByText(name, { exact: true })).toBeVisible();
    expect(uploads).toEqual([]);
    expect(await libraryModels()).toEqual(before);
    await review.getByRole("button", { name: "Use existing Model", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    const completion = page.locator("[data-sonner-toast]").filter({
      hasText: "Saved to an existing Model. Open it to review files and revisions.",
    });
    await expect(completion).toBeVisible({ timeout: 60_000 });
    await expect(page.getByRole("button", { name: "Notifications" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(uploads).toHaveLength(1);
    expect(await libraryModels()).toEqual(before);
    const origin = new URL(page.url());
    await completion.getByRole("button", { name: "Open Model", exact: true }).click();
    const returning = new URLSearchParams({ return: origin.pathname + origin.search });
    await expect(page).toHaveURL(`/models/${modelId}?${returning}`);
    await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Notifications" }).click();
    const duplicate = page
      .getByText(`Upload ${requested}`, { exact: true })
      .locator("..")
      .locator("..");
    await expect(duplicate.getByText("completed", { exact: true })).toBeVisible({
      timeout: 60_000,
    });
    await expect(
      duplicate.getByText("Saved to an existing Model. Open it to review files and revisions.", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(duplicate.getByRole("link", { name: "Open Model", exact: true })).toHaveAttribute(
      "href",
      href!,
    );
    await page.reload();
    await page.getByRole("button", { name: "Notifications" }).click();
    await duplicate.getByRole("link", { name: "Open Model", exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/models/${modelId}$`));
    await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
    await expect(page.getByText(`Upload ${requested}`, { exact: true })).toHaveCount(0);
    const detail = await (await page.request.get(`/api/v1/models/${modelId}`)).json();
    expect(detail.name).toBe(name);
    for (const artifact of detail.files) {
      const response = await page.request.get(`/api/v1/files/${artifact.id}/download`);
      expect(response.ok()).toBe(true);
      expect(await response.body()).toEqual(file.buffer);
    }
    expect((await page.request.delete(`/api/v1/models/${modelId}`)).ok()).toBe(true);
  });
});
