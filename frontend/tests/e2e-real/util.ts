import {
  expect,
  type APIResponse,
  type Locator,
  type Page,
  type Response,
  type TestInfo,
} from "@playwright/test";
import { execFile } from "node:child_process";
import { seedEnvironment } from "../../scripts/playwright-installation";
import { writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { promisify } from "node:util";
import type { JobAccepted } from "@/types";
import { settleLibraryRead } from "../e2e/_library";
import { ADMIN } from "./helpers";

/** Default visual review state: the main navigation leaves room for the page. */
export async function collapseNavigationSidebar(page: Page): Promise<void> {
  const toggle = page.getByRole("button", { name: "Toggle sidebar", exact: true });
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute("aria-expanded")) === "true") await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("#collections-pane")).toHaveCSS("width", "0px");
}

/** Reveal a collection card that may be outside the initial strip. */
export async function revealCollectionCard(page: Page, path: string): Promise<Locator> {
  const shelf = page.getByRole("main").getByRole("region", { name: "Collections", exact: true });
  await settleLibraryRead(page, shelf);
  const card = shelf.locator(`[data-collection-path="${path}"]`);
  const more = shelf.getByRole("button", { name: /^\d+ more$/ });
  await expect(card.or(more).first()).toBeVisible();
  if (!(await card.isVisible())) await more.click();
  await expect(card).toBeVisible();
  return card;
}

/** Read original embedded settings verbatim; never synthesize missing print metadata. */
export async function reviewArchiveSettings(
  archivePath: string,
): Promise<Record<string, string[]>> {
  const { stdout } = await promisify(execFile)("python3", [
    "-c",
    `
import json, sys, zipfile
keys = ("filament_type =", "layer_height =", "nozzle_diameter =", "printer_model =", "nozzle_temperature =", "bed_temperature =", "wall_loops =", "sparse_infill_density =", "total layer number:", "model printing time:", "total estimated time:", "total filament weight [g]")
with zipfile.ZipFile(sys.argv[1]) as archive:
    result = {}
    for name in archive.namelist():
        if name.endswith(".gcode"):
            with archive.open(name) as source:
                result[name] = [line.decode("utf-8", errors="replace").strip() for line in source if any(line.startswith(("; " + key).encode()) for key in keys)]
print(json.dumps(result))
`,
    archivePath,
  ]);
  return JSON.parse(stdout);
}

/** Private, ordered review evidence. A completed journey is not a clean UI audit. */
export function detailReviewRecorder(page: Page, info: TestInfo) {
  const states: { name: string; image: string; evidence: string; semantics: string }[] = [];
  const diagnostics: { state: string; kind: string; message: string }[] = [];
  let activeState = "setup";
  const note = (kind: string, message: string) =>
    diagnostics.push({ state: activeState, kind, message });
  const consoleListener = (message: import("@playwright/test").ConsoleMessage) => {
    if (["error", "warning"].includes(message.type())) note(message.type(), message.text());
  };
  const errorListener = (error: Error) => note("pageerror", error.message);
  const responseListener = (response: Response) => {
    if (response.status() >= 400)
      note("http", `${response.status()} ${new URL(response.url()).pathname}`);
  };
  const failedListener = (request: import("@playwright/test").Request) =>
    note("requestfailed", `${new URL(request.url()).pathname}: ${request.failure()?.errorText}`);
  page.on("console", consoleListener);
  page.on("pageerror", errorListener);
  page.on("response", responseListener);
  page.on("requestfailed", failedListener);
  const save = async <T extends object>(name: string, value: T) => {
    await writeFile(info.outputPath(name), JSON.stringify(value, null, 2));
  };
  return {
    save,
    mark(name: string) {
      activeState = name;
    },
    async capture(name: string) {
      activeState = name;
      expect(page.viewportSize()).toEqual({ width: 1920, height: 1080 });
      expect(await page.evaluate(() => devicePixelRatio)).toBe(1);
      await expect(
        page.getByRole("button", { name: "Toggle sidebar", exact: true }),
      ).toHaveAttribute("aria-expanded", "false");
      await page.evaluate(() => document.fonts.ready);
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      const stem = `${String(states.length + 1).padStart(2, "0")}-${name}`;
      await page.screenshot({
        path: info.outputPath(`${stem}.png`),
        animations: "disabled",
        timeout: 90_000,
      });
      const evidence = await page.evaluate(() => {
        // Model detail currently has no <main> landmark. Start from the body
        // so a missing landmark cannot silently produce an empty inventory.
        const roots = [document.body];
        const elements = [
          ...new Set(
            roots.flatMap((root) => [
              ...root.querySelectorAll<HTMLElement>(
                "button, input, select, a, [role=tab], h1, h2, h3, dt, dd, label, p, th, td",
              ),
            ]),
          ),
        ];
        const entries = elements
          .filter(
            (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden",
          )
          .map((el) => {
            const box = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            const interactive = el.matches('button, input, select, a, [role="tab"]');
            const clips: string[] = [];
            const scrolls: string[] = [];
            for (let parent = el.parentElement; parent; parent = parent.parentElement) {
              const pstyle = getComputedStyle(parent);
              const pbox = parent.getBoundingClientRect();
              const outsideX = box.left < pbox.left - 1 || box.right > pbox.right + 1;
              const outsideY = box.top < pbox.top - 1 || box.bottom > pbox.bottom + 1;
              const label = parent.getAttribute("aria-label") ?? parent.tagName;
              if (
                (outsideX && /hidden|clip/.test(pstyle.overflowX)) ||
                (outsideY && /hidden|clip/.test(pstyle.overflowY))
              )
                clips.push(label);
              if (
                (outsideX && /auto|scroll/.test(pstyle.overflowX)) ||
                (outsideY && /auto|scroll/.test(pstyle.overflowY))
              )
                scrolls.push(label);
            }
            const inViewport =
              box.top >= 0 && box.left >= 0 && box.bottom <= innerHeight && box.right <= innerWidth;
            const hit =
              inViewport && interactive
                ? document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)
                : null;
            return {
              tag: el.tagName,
              role: el.getAttribute("role"),
              text: (el.getAttribute("aria-label") ?? el.textContent ?? "")
                .trim()
                .replace(/\s+/g, " "),
              interactive,
              disabled: el.matches(":disabled"),
              pressed: el.getAttribute("aria-pressed"),
              selected: el.getAttribute("aria-selected"),
              region:
                el.closest("[aria-label][role], aside[aria-label]")?.getAttribute("aria-label") ??
                null,
              box: { x: box.x, y: box.y, width: box.width, height: box.height },
              inViewport,
              clippedBy: clips,
              outsideScrollport: scrolls,
              coveredAtCenter:
                interactive &&
                inViewport &&
                !clips.length &&
                !scrolls.length &&
                hit !== null &&
                !el.contains(hit),
              typography: {
                size: style.fontSize,
                weight: style.fontWeight,
                family: style.fontFamily,
                color: style.color,
                lineHeight: style.lineHeight,
              },
            };
          });
        return {
          url: location.pathname,
          dark: document.documentElement.classList.contains("dark"),
          horizontalOverflow: document.documentElement.scrollWidth > innerWidth,
          entries,
        };
      });
      expect(evidence.entries.some((entry) => entry.interactive)).toBe(true);
      await save(`${stem}.json`, evidence);
      await writeFile(
        info.outputPath(`${stem}.aria.txt`),
        await page.locator("body").ariaSnapshot(),
      );
      states.push({
        name,
        image: `${stem}.png`,
        evidence: `${stem}.json`,
        semantics: `${stem}.aria.txt`,
      });
      await save("manifest.json", {
        viewport: { width: 1920, height: 1080, deviceScaleFactor: 1 },
        states,
        diagnostics,
      });
    },
    async finish(journeyCompleted: boolean) {
      page.off("console", consoleListener);
      page.off("pageerror", errorListener);
      page.off("response", responseListener);
      page.off("requestfailed", failedListener);
      await save("manifest.json", {
        viewport: { width: 1920, height: 1080, deviceScaleFactor: 1 },
        states,
        diagnostics,
        journeyCompleted,
      });
      const escape = (value: string) =>
        value.replace(
          /[&<>"']/g,
          (char) =>
            ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]!,
        );
      await writeFile(
        info.outputPath("index.html"),
        `<!doctype html><meta charset="utf-8"><title>Model detail review</title><style>body{font:16px system-ui;max-width:1500px;margin:2rem auto;padding:0 1rem}img{width:100%;border:1px solid #888}article{margin:3rem 0}nav{display:flex;gap:1rem;flex-wrap:wrap}a{color:#1674c8}</style><h1>Model detail review</h1><p>1920×1080 · DPR 1 · collapsed navigation. Captures and diagnostics are evidence for human review, not a design or accessibility pass.</p><p><a href="manifest.json">Manifest and runtime diagnostics</a> · <a href="metadata.json">Input metadata and persisted revisions</a></p><nav>${states.map((state) => `<a href="#${escape(state.name)}">${escape(state.name)}</a>`).join("")}</nav>${states.map((state) => `<article id="${escape(state.name)}"><h2>${escape(state.name)}</h2><p><a href="${state.evidence}">Layout and typography</a> · <a href="${state.semantics}">ARIA snapshot</a></p><a href="${state.image}"><img loading="lazy" src="${state.image}" alt="${escape(state.name)}"></a></article>`).join("")}`,
      );
      await info.attach("model-detail-review", {
        path: info.outputPath("index.html"),
        contentType: "text/html",
      });
    },
  };
}

/** The new backup, as the finished `backups.create` Job reports it. */
export interface CreatedBackup {
  backup_id: string;
  created_at: string;
  source_ref: string;
  location: string;
  outcome: string | null;
  run_id: string | null;
  archive_sha256: string | null;
  destination_results: Array<{
    id: string;
    name: string;
    outcome: string;
    key: string | null;
  }> | null;
}

/**
 * Follow an accepted `POST /api/v1/backups` to the backup it produced.
 *
 * A manual backup is a Job: the POST answers 202 with its id, and the
 * completed Job's result is the backup.
 */
export async function backupFromAccepted(
  page: Page,
  accepted: Response | APIResponse,
): Promise<CreatedBackup> {
  const backup = await completedJob<CreatedBackup>(page, accepted);
  expect(backup).not.toBeNull();
  return backup!;
}

/** Follow an accepted (202) request to its completed Job; returns the Job's result. */
export async function completedJob<T>(
  page: Page,
  accepted: Response | APIResponse,
): Promise<T | null> {
  expect(accepted.status()).toBe(202);
  const { job_id }: { job_id: string } = await accepted.json();
  let result: T | null = null;
  await expect
    .poll(
      async () => {
        const job: { state: string; error: string | null; result: T | null } = await (
          await page.request.get(`/api/v1/jobs/${job_id}`)
        ).json();
        if (job.state === "completed") result = job.result;
        return job.state === "failed" ? `failed: ${job.error}` : job.state;
      },
      { timeout: 120_000 },
    )
    .toBe("completed");
  return result;
}

/** Take a manual backup through the API and wait for it to exist. */
export async function createBackupViaApi(page: Page): Promise<CreatedBackup> {
  return backupFromAccepted(page, await page.request.post("/api/v1/backups"));
}

/** A restore signs everybody out: the app must offer the sign-in form, and it must work. */
export async function signInAfterRestore(page: Page): Promise<void> {
  const signIn = page.getByRole("button", { name: "Sign in", exact: true });
  await expect(signIn).toBeVisible();
  await page.getByLabel("Username").fill(ADMIN.username);
  await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
  await signIn.click();
  await expect(signIn).toHaveCount(0);
}

/** Seed time-expired bytes in this suite's disposable database, never the live library. */
export async function seedExpiredStaging(): Promise<{ itemId: number; path: string }> {
  const backend = resolve("../backend");
  const { stdout } = await promisify(execFile)(
    resolve(backend, ".venv/bin/python"),
    ["-m", "tests.fakes.storage_cleanup_seed"],
    { cwd: backend, env: seedEnvironment(process.env) },
  );
  return JSON.parse(stdout);
}

/** Toolbar actions use native button semantics on every viewport. */
export function libraryTool(page: Page, name: "New collection") {
  return page.getByRole("main").getByRole("button", { name, exact: true });
}

// The backend dedupes files by content hash, so the bytes must be unique per
// model — embed the name so each upload creates a distinct model.
export function gcodeFor(name: string): string {
  return [
    `; generated by e2e for ${name}`,
    "; estimated printing time (normal mode) = 30m 12s",
    "; filament used [g] = 6.8",
    "G28",
    "G1 Z0.2 F300",
  ].join("\n");
}

function bgcodeBlock(type: number, params: Buffer, data: Buffer): Buffer {
  const header = Buffer.alloc(8);
  header.writeUInt16LE(type, 0);
  header.writeUInt16LE(0, 2);
  header.writeUInt32LE(data.length, 4);
  return Buffer.concat([header, params, data]);
}

/** A minimal valid PrusaSlicer BGCODE container with unique slicer metadata. */
export function bgcodeFor(name: string): Buffer {
  const header = Buffer.alloc(10);
  header.write("GCDE", 0, "ascii");
  header.writeUInt32LE(1, 4);
  header.writeUInt16LE(0, 8);

  const metadataParams = Buffer.alloc(2);
  const metadata = Buffer.from(
    `Producer=PrusaSlicer 2.8.0\nfilament_type=PETG\nmodel_name=${name}\n`,
  );
  const gcodeParams = Buffer.alloc(2);
  gcodeParams.writeUInt16LE(2, 0);

  return Buffer.concat([
    header,
    bgcodeBlock(0, metadataParams, metadata),
    bgcodeBlock(1, gcodeParams, Buffer.from(`binary-body-${name}`)),
  ]);
}

// A minimal single-triangle ASCII STL; the solid name keeps the bytes unique.
export function stlFor(name: string): string {
  return [
    `solid ${name}`,
    "facet normal 0 0 1",
    " outer loop",
    "  vertex 0 0 0",
    "  vertex 1 0 0",
    "  vertex 0 1 0",
    " endloop",
    "endfacet",
    `endsolid ${name}`,
  ].join("\n");
}

export function boxStl(name: string, [x0, y0, z0]: number[], [x1, y1, z1]: number[]): string {
  const v = [
    [x0, y0, z0],
    [x1, y0, z0],
    [x1, y1, z0],
    [x0, y1, z0],
    [x0, y0, z1],
    [x1, y0, z1],
    [x1, y1, z1],
    [x0, y1, z1],
  ];
  const faces = [
    [0, 2, 1],
    [0, 3, 2],
    [4, 5, 6],
    [4, 6, 7],
    [0, 1, 5],
    [0, 5, 4],
    [1, 2, 6],
    [1, 6, 5],
    [2, 3, 7],
    [2, 7, 6],
    [3, 0, 4],
    [3, 4, 7],
  ];
  const facets = faces.map((face) =>
    ["facet normal 0 0 0", " outer loop"]
      .concat(face.map((corner) => `  vertex ${v[corner].join(" ")}`))
      .concat([" endloop", "endfacet"])
      .join("\n"),
  );
  return [`solid ${name}`, ...facets, `endsolid ${name}`].join("\n");
}

export function modelCard(page: Page, name: string) {
  return page.getByRole("main").locator('a[href^="/models/"]').filter({ hasText: name });
}

/** Open the full Model page through the Library inspector's explicit link. */
export async function openModelPage(page: Page, name: string): Promise<void> {
  const openPage = page
    .locator("#model-drawer")
    .getByRole("link", { name: "Open page", exact: true });
  // A Library read that lands with the click replaces the inspector's scope,
  // so the drawer can stay closed. Choose the card again until it opens.
  await expect(async () => {
    if (!(await openPage.isVisible())) await modelCard(page, name).click();
    await expect(openPage).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 15_000 });
  await openPage.click();
  await expect(page).toHaveURL(/\/models\/\d+(?:\?|$)/);
}

export function modelActionItem(page: Page, name: "Share" | "Edit details" | "Delete model") {
  return page.getByRole("menuitem", { name, exact: true });
}

export async function clickModelAction(
  page: Page,
  name: "Share" | "Edit details" | "Delete model",
): Promise<void> {
  await page.getByRole("button", { name: "More model actions", exact: true }).click();
  await modelActionItem(page, name).click();
}

export async function createCollectionViaVault(
  page: Page,
  name: string,
  parent?: string,
): Promise<void> {
  await page.goto(parent ? `/?c=${encodeURIComponent(parent)}` : "/?type=all");
  // The creation controls appear before the selected parent has resolved.
  // Its heading is published with the loaded collection snapshot.
  if (parent) {
    await settleLibraryRead(
      page,
      page.getByRole("main").getByRole("heading", {
        name: parent.slice(parent.lastIndexOf("/") + 1),
        exact: true,
      }),
    );
  }
  await libraryTool(page, "New collection").click();
  const input = page
    .getByRole("dialog", { name: "New collection", exact: true })
    .getByRole("textbox", { name: "Name", exact: true })
    .or(page.getByRole("textbox", { name: "Collection name", exact: true }));
  await input.fill(name);
  await input.press("Enter");
  await expect(input).toBeHidden();
  if (parent) {
    await expect(page.locator(`[data-collection-path="${parent}/${name}"]`)).toBeVisible();
  } else {
    await expect(page.locator("aside").getByRole("treeitem", { name, exact: true })).toBeVisible();
  }
}

/** Open the page of a person, where everything they can use is chosen. */
export async function openPersonAccess(page: Page, username: string): Promise<void> {
  await page.goto("/settings?section=access");
  await page.getByRole("button", { name: `Open ${username}`, exact: true }).click();
  await expect(page.getByRole("heading", { name: username, exact: true })).toBeVisible();
}

/** The row of a collection that a person can open, by its full path. */
export function collectionAccess(page: Page, path: string): Locator {
  return page
    .getByRole("list", { name: "Collections", exact: true })
    .getByRole("listitem")
    .filter({ has: page.getByText(path.replaceAll("/", " / "), { exact: true }) });
}

/** Give a person a role on a collection through Settings. */
export async function grantCollection(
  page: Page,
  collection: string,
  username: string,
  role: "View" | "Edit",
): Promise<void> {
  await openPersonAccess(page, username);
  await page.getByRole("button", { name: "Add collections", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: `Add collections for ${username}`, exact: true });
  await dialog.getByRole("searchbox", { name: "Search collections" }).fill(collection);
  await dialog.getByRole("checkbox", { name: collection, exact: true }).check();
  if (role !== "View") {
    await dialog.getByRole("button", { name: "Access: View", exact: true }).click();
    await page.getByRole("menuitemradio", { name: new RegExp(`^${role}`) }).click();
  }
  await dialog.getByRole("button", { name: "Add 1 collection", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(
    collectionAccess(page, collection).getByRole("button", {
      name: `Access to ${collection}: ${role}`,
    }),
  ).toBeVisible();
}

/** Take a collection away from the person whose page is open. */
export async function withdrawCollection(page: Page, collection: string): Promise<void> {
  const row = collectionAccess(page, collection);
  await row.getByRole("button", { name: /^Access to / }).click();
  await page.getByRole("menuitem", { name: "Remove access", exact: true }).click();
  await expect(row).toHaveCount(0);
}

/** The row of an account in the list of people. */
export function personRow(page: Page, username: string): Locator {
  return page
    .getByRole("table", { name: "Users", exact: true })
    .getByRole("row", { name: username, exact: true });
}

/** Create a person who is not an administrator through Settings, which then opens their page. */
export async function createUser(
  page: Page,
  { username, password }: { username: string; password: string },
): Promise<void> {
  await page.goto("/settings?section=access");
  await page.getByRole("button", { name: "Create user", exact: true }).click();
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Initial password").fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await expect(page.getByRole("heading", { name: username, exact: true })).toBeVisible();
}

/** Create a key for the whole account through Settings and close the only view of its secret. */
export async function createApiKey(page: Page, name: string): Promise<string> {
  await page.goto("/settings?section=api");
  await page.getByRole("button", { name: "Create key", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Create API key", exact: true });
  await dialog.getByLabel("Name", { exact: true }).fill(name);
  await dialog.getByRole("radio", { name: /^Full account/ }).check();
  await dialog.getByRole("button", { name: "Create key", exact: true }).click();
  const ready = page.getByRole("dialog", { name: `${name} is ready`, exact: true });
  const secret = await ready.locator("code").filter({ hasText: /^psk_/ }).innerText();
  await ready.getByRole("button", { name: "Done", exact: true }).click();
  await expect(ready).toHaveCount(0);
  return secret.trim();
}

/** The row of an API key in Settings. */
export function apiKeyRow(page: Page, name: string): Locator {
  return page
    .getByRole("table", { name: "API keys", exact: true })
    .getByRole("row", { name, exact: true });
}

/** Revoke an API key from its row in Settings. */
export async function revokeApiKey(page: Page, name: string): Promise<void> {
  await apiKeyRow(page, name)
    .getByRole("button", { name: `Revoke ${name}`, exact: true })
    .click();
  await page
    .getByRole("dialog", { name: "Revoke this API key?", exact: true })
    .getByRole("button", { name: "Revoke API key", exact: true })
    .click();
  await expect(apiKeyRow(page, name)).toHaveCount(0);
}

/**
 * The row of a backup in Settings. Rows are named by the minute of the backup and listed newest
 * first, so of two from one minute this is the newer one.
 */
export function backupRow(page: Page, { created_at }: { created_at: string }): Locator {
  const instant = new Date(
    /(?:Z|[+-]\d{2}:\d{2})$/.test(created_at) ? created_at : `${created_at}Z`,
  );
  const name = new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "short" }).format(
    instant,
  );
  return page
    .getByRole("table", { name: "Your backups", exact: true })
    .getByRole("row", { name, exact: true })
    .first();
}

/** Choose what to do with a backup from the menu of its row. */
export async function chooseBackupAction(
  row: Locator,
  action: "Download" | "Details" | "Delete backup",
): Promise<void> {
  await row.getByRole("button", { name: /^More actions for / }).click();
  await row.page().getByRole("menuitem", { name: action, exact: true }).click();
}

type FixtureUpload = { name: string; mimeType: string; buffer: Buffer };
type UploadOpts = {
  mesh?: boolean;
  gcode?: boolean;
  collection?: string;
  tag?: string;
  meshFile?: FixtureUpload;
  gcodeFile?: FixtureUpload;
};

type IngestFixtureMultipart = {
  file: FixtureUpload;
  model_name: string;
  tags?: string;
  collection?: string;
};

/** Prepare a single-file Model for tests whose browser flow begins after import. */
export async function ingestModelFixture(
  page: Page,
  name: string,
  artifact: "stl" | "gcode",
  options: { tag?: string; collection?: string } = {},
): Promise<JobAccepted> {
  const isMesh = artifact === "stl";
  const multipart: IngestFixtureMultipart = {
    file: {
      name: `${name}.${artifact}`,
      mimeType: isMesh ? "model/stl" : "text/plain",
      buffer: Buffer.from(isMesh ? stlFor(name) : gcodeFor(name)),
    },
    model_name: name,
  };
  if (options.tag !== undefined) multipart.tags = options.tag;
  if (options.collection !== undefined) multipart.collection = options.collection;
  const accepted = await page.request.post(`/api/v1/ingest/${isMesh ? "model" : "orca"}`, {
    multipart,
  });
  await completedJob(page, accepted);
  return accepted.json();
}

export async function selectUploadCollection(page: Page, dialog: Locator, collection: string) {
  await dialog.getByRole("button", { name: "Collection", exact: true }).click();
  // Search paginated results by leaf name, then select the full displayed path.
  await page
    .getByRole("textbox", { name: "Find destination", exact: true })
    .fill(collection.slice(collection.lastIndexOf("/") + 1));
  const path = collection.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  await page.getByRole("option", { name: new RegExp(`^${path} \\(\\d+\\)$`) }).click();
}

// Upload a model through the real upload flow and wait for async ingestion to
// surface it. With a collection it lands inside that collection, not at root.
export async function uploadModel(page: Page, name: string, opts: UploadOpts = {}): Promise<void> {
  const { mesh = Boolean(opts.meshFile), gcode = true, collection, tag } = opts;
  await page.goto("/?type=all");
  await page.getByRole("button", { name: "Upload", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload model" });
  await expect(dialog).toBeVisible();

  if (gcode) {
    await page.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles(
      opts.gcodeFile ?? {
        name: `${name}.gcode`,
        mimeType: "text/plain",
        buffer: Buffer.from(gcodeFor(name)),
      },
    );
  }
  if (mesh) {
    await page
      .locator('input[accept=".stl,.3mf,.obj,.glb,.gltf,.ply,.3dm,.fbx,.step,.stp,.dxf,.ctb,.goo"]')
      .setInputFiles(
        opts.meshFile ?? {
          name: `${name}.stl`,
          mimeType: "model/stl",
          buffer: Buffer.from(stlFor(name)),
        },
      );
  }
  await dialog.getByLabel("Model name").fill(name);

  if (collection) await selectUploadCollection(page, dialog, collection);
  if (tag) {
    const tagInput = dialog.getByPlaceholder("Add tags");
    await tagInput.fill(tag);
    await tagInput.press("Enter");
    await expect(dialog.getByRole("button", { name: `Remove ${tag}`, exact: true })).toBeVisible();
  }

  await page.getByRole("button", { name: /upload to library/i }).click();
  await expect(dialog).toHaveCount(0);

  if (mesh || gcode) {
    // Every resumable upload has browser-owned transfer/finalization steps.
    // Wait for Task Center completion before navigating away from that owner.
    await page.getByRole("button", { name: "Notifications" }).click();
    const taskHeader = page.getByText(`Upload ${name}`, { exact: true }).locator("..");
    await expect(taskHeader.getByText("completed", { exact: true })).toBeVisible({
      timeout: 120_000,
    });
    await page.getByRole("button", { name: "Notifications" }).click();
  }

  const view = collection ? `/?c=${encodeURIComponent(collection)}` : "/?type=all";
  await page.goto(view);
  await settleLibraryRead(page, modelCard(page, name));
  if (tag) {
    const href = await modelCard(page, name).getAttribute("href");
    expect(href).toMatch(/^\/models\/\d+/);
    const modelId = href!.match(/^\/models\/(\d+)/)![1];
    const detail = await page.request.get(`/api/v1/models/${modelId}`);
    expect(detail.ok()).toBe(true);
    expect((await detail.json()).tags).toEqual(expect.arrayContaining([tag]));
  }
}

export function uploadGcodeModel(page: Page, name: string): Promise<void> {
  return uploadModel(page, name, { gcode: true });
}

/** Reveal advanced controls while preserving the collection navigation. */
export async function openFilters(page: Page) {
  const button = page
    .getByRole("button", { name: "Filters", exact: true })
    .filter({ visible: true });
  if ((await button.getAttribute("aria-expanded")) !== "true") await button.click();
}

/** Follow one explicit stale-page recovery before establishing a reading anchor. */
