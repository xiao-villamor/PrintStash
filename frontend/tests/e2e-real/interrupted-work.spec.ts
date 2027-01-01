/**
 * What a person sees when the server dies in the middle of their work.
 *
 * Every test ends the real backend with SIGKILL while an upload or a derivative has
 * started and has not finished, starts it again over the same data, and looks at the page
 * that was open all the time. When one goes red, a crash or a power cut costs a user a
 * file, leaves a Model without its file, creates a second one, or leaves a page that
 * waits for ever.
 *
 * The moment of the kill is never a guess. An upload is interrupted while its Model is in
 * the library and its file is not, the worst moment to stop for good: a trigger added from
 * outside keeps the server from ever finishing the write of that file, and goes away once
 * the server is dead. Of a derivative, `interrupt` holds the database's only write lock
 * while it looks, so what it saw is still true when the process dies. If that work already
 * ended, the test fails instead of proving nothing; a file to read is long enough for it.
 *
 * `watch` proves that the page was never reloaded and that its live connection came back.
 * Each test starts the server twice, and one start may take half a minute.
 */
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { setImmediate as turn } from "node:timers/promises";
import type { Locator } from "@playwright/test";
import type { DerivativeRead, ModelRead } from "@/types";
import { resume, type Installation } from "./harness/installation";
import { signalTo, untilGone } from "./harness/processes";
import { SOURCE_ADMIN, expect, test, type Site } from "./installations/fixtures";
import type { Page } from "./helpers";
import { gcodeFor, modelCard, openModelPage, stlFor } from "./util";

const POINT_TIMEOUT_MS = 60_000;
const RECOVERY = { timeout: 90_000 };

type Point = {
  underWay: string;
  over: string;
};

const INGESTING = `SELECT 1 FROM jobs, models
  WHERE jobs.kind = 'ingestion.artifact_upload' AND jobs.state = 'running'
  AND models.name <> '__external__' AND NOT EXISTS (
    SELECT 1 FROM files WHERE files.model_id = models.id
  )`;

const NEVER_FINISH_A_FILE = `CREATE TRIGGER never_finish_a_file BEFORE INSERT ON files BEGIN
  SELECT count(*) FROM (
    WITH RECURSIVE endless(step) AS (SELECT 1 UNION ALL SELECT step + 1 FROM endless)
    SELECT step FROM endless
  );
END`;

const deriving = (kind: "thumbnail" | "metadata"): Point => ({
  underWay: `SELECT 1 FROM artifact_derivatives WHERE kind = '${kind}' AND state = 'running'`,
  over: `SELECT 1 FROM artifact_derivatives
    WHERE kind = '${kind}' AND state NOT IN ('queued', 'running')`,
});

function openDatabase({ dataRoot }: Installation) {
  return new DatabaseSync(join(dataRoot, "db/printstash.sqlite"));
}

async function killBackend({ home }: Installation) {
  await untilGone(home, {
    kept: ({ service }) => service !== "backend",
    step: ({ pid }) => signalTo(pid, "SIGKILL"),
  });
}

async function interrupt(
  installation: Installation,
  { underWay, over }: Point,
  meanwhile: () => Promise<void> = async () => {},
) {
  const database = openDatabase(installation);
  try {
    database.exec("PRAGMA busy_timeout = 5000");
    const seen = (query: string) => database.prepare(query).get() !== undefined;
    const deadline = Date.now() + POINT_TIMEOUT_MS;
    for (;;) {
      database.exec("BEGIN IMMEDIATE");
      if (seen(underWay)) break;
      const missed = seen(over);
      database.exec("ROLLBACK");
      if (missed) throw new Error("The work ended before it could be interrupted");
      if (Date.now() > deadline) throw new Error("The work to interrupt never started");
      await turn();
    }
    await meanwhile();
    await killBackend(installation);
    expect(seen(underWay), "the work was still under way when the server died").toBe(true);
  } finally {
    database.close();
  }
}

async function interruptUpload(
  installation: Installation,
  upload: () => Promise<void>,
  meanwhile: () => Promise<void> = async () => {},
) {
  const database = openDatabase(installation);
  try {
    database.exec("PRAGMA busy_timeout = 5000");
    const halfway = () => database.prepare(INGESTING).get() !== undefined;
    database.exec(NEVER_FINISH_A_FILE);
    await upload();
    await expect.poll(halfway, { timeout: POINT_TIMEOUT_MS }).toBe(true);
    await meanwhile();
    await killBackend(installation);
    database.exec("DROP TRIGGER never_finish_a_file");
    expect(halfway(), "the work was still under way when the server died").toBe(true);
  } finally {
    database.close();
  }
}

type Upload = { name: string; mimeType: string; buffer: Buffer };

const mesh = (name: string): Upload => ({
  name: `${name}.stl`,
  mimeType: "model/stl",
  buffer: Buffer.from(stlFor(name)),
});

const gcode = (name: string): Upload => ({
  name: `${name}.gcode`,
  mimeType: "text/plain",
  buffer: Buffer.from(`${gcodeFor(name)}\n${"G1 X10 Y10 E0.1\n".repeat(200_000)}`),
});

async function submit(page: Page, name: string, file: Upload) {
  await page.getByRole("button", { name: "Upload", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload model" });
  const kind = file.name.endsWith(".stl") ? ".stl" : ".gcode";
  await dialog.locator(`input[type="file"][accept^="${kind}"]`).setInputFiles(file);
  await dialog.getByLabel("Model name").fill(name);
  await dialog.getByRole("button", { name: /upload to library/i }).click();
}

function taskOf(page: Page, name: string): Locator {
  return page.getByText(`Upload ${name}`, { exact: true }).locator("..").locator("..");
}

async function watch(page: Page) {
  const opened = () => page.evaluate(() => performance.timeOrigin);
  const before = await opened();
  let notices = 0;
  page.on("websocket", (socket) => {
    if (socket.url().includes("/api/v1/events/ws")) socket.on("framereceived", () => notices++);
  });
  return async () => {
    expect(notices, "the open page is connected to the new server").toBeGreaterThan(0);
    expect(await opened(), "the page was never reloaded").toBe(before);
  };
}

async function read<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1/${path}`);
  expect(response.status(), path).toBe(200);
  return response.json();
}

async function onlyFile(page: Page) {
  const models = await read<{ id: number }[]>(page, "models?limit=100");
  expect(models).toHaveLength(1);
  const { files } = await read<ModelRead>(page, `models/${models[0].id}`);
  expect(files).toHaveLength(1);
  return files[0];
}

async function expectOneModel(page: Page, name: string, { buffer }: Upload) {
  const models = await read<{ name: string }[]>(page, "models?limit=100");
  expect(models.map((model) => model.name)).toEqual([name]);
  const { id } = await onlyFile(page);
  const content = await page.request.get(`/api/v1/files/${id}/download`);
  expect((await content.body()).equals(buffer), "the stored bytes are the chosen ones").toBe(true);
}

async function installed(site: Site) {
  test.setTimeout(240_000);
  const installation = await site.install("source", SOURCE_ADMIN);
  return { installation, page: await site.signIn(installation, SOURCE_ADMIN) };
}

const FINALIZE = /\/artifact-uploads\/[^/]+\/finalize$/;

async function withholdAnswer(page: Page) {
  let lose = () => {};
  const lost = new Promise<void>((resolve) => {
    lose = resolve;
  });
  await page.route(
    FINALIZE,
    async (route) => {
      await Promise.all([route.fetch().catch(() => null), lost]);
      await route.abort("connectionreset");
    },
    { times: 1 },
  );
  return lose;
}

const unfinished = /^(pending|running)$/;

test.describe("work the server was doing when it died", () => {
  test("finishes an upload that was being processed", async ({ site }) => {
    const name = "interrupted-upload";
    const file = mesh(name);
    const { installation, page } = await installed(site);
    const answered = page.waitForResponse(FINALIZE);
    await interruptUpload(
      installation,
      () => submit(page, name, file),
      async () => {
        await (await answered).finished();
      },
    );
    const recovered = await watch(page);
    await page.getByRole("button", { name: "Notifications" }).click();
    await expect(taskOf(page, name).getByText(unfinished)).toBeVisible();

    await resume(installation.home, ["backend"]);

    await expect(taskOf(page, name).getByText("completed", { exact: true })).toBeVisible(RECOVERY);
    await expect(taskOf(page, name).getByRole("link", { name: "Open Model" })).toBeVisible();
    await expect(modelCard(page, name)).toHaveCount(1);
    await expectOneModel(page, name, file);
    await recovered();
  });

  for (const { output, kind, tab, file, expectUnfinished, expectFinished } of [
    {
      output: "thumbnail",
      kind: "thumbnail",
      tab: /^Files/,
      file: mesh("interrupted-mesh"),
      expectUnfinished: (page: Page) =>
        expect(
          page
            .getByRole("tabpanel", { name: "Files" })
            .getByRole("status")
            .filter({ hasText: /^Preparing .*Preview/ }),
        ).toBeVisible(),
      expectFinished: async (page: Page) => {
        await expect(page.getByText(/^Preparing /)).toHaveCount(0, RECOVERY);
        await page
          .getByRole("navigation", { name: "Breadcrumbs" })
          .getByRole("link", { name: "Back", exact: true })
          .click();
        const image = modelCard(page, "interrupted-mesh").getByRole("img");
        await expect
          .poll(() => image.evaluate<number, HTMLImageElement>((node) => node.naturalWidth))
          .toBeGreaterThan(0);
      },
    },
    {
      output: "G-code reading",
      kind: "metadata",
      tab: /^Print /,
      file: gcode("interrupted-gcode"),
      expectUnfinished: async (page: Page) => {
        await expect(page.getByRole("button", { name: "Preview G-code" })).toBeVisible();
        await expect(page.getByText("30m 12s")).toHaveCount(0);
      },
      expectFinished: (page: Page) =>
        expect(page.getByText("30m 12s").first()).toBeVisible(RECOVERY),
    },
  ] as const)
    test(`finishes a ${output} that was being produced`, async ({ site }) => {
      const name = file.name.replace(/\.\w+$/, "");
      const { installation, page } = await installed(site);
      await submit(page, name, file);
      await interrupt(installation, deriving(kind), async () => {
        await openModelPage(page, name);
        await page.getByRole("tab", { name: tab }).click();
        await expectUnfinished(page);
      });
      const recovered = await watch(page);

      await resume(installation.home, ["backend"]);

      await expectFinished(page);
      await expectOneModel(page, name, file);
      const { id } = await onlyFile(page);
      const outputs = await read<DerivativeRead[]>(page, `files/${id}/derivatives`);
      expect(outputs.find((one) => one.kind === kind)).toMatchObject({ state: "ready" });
      await recovered();
    });

  for (const { does, meanwhile } of [
    { does: "only waits", meanwhile: async () => {} },
    {
      does: "uploads the file again",
      meanwhile: async (page: Page, name: string, file: Upload) => {
        await expect(modelCard(page, name)).toBeVisible(RECOVERY);
        await submit(page, name, file);
        await page
          .getByRole("dialog", { name: "Already in your Library" })
          .getByRole("button", { name: "Use existing Model" })
          .click();
      },
    },
  ])
    test(`keeps one Model when a user who got no answer ${does}`, async ({ site }) => {
      const name = "unanswered-upload";
      const file = mesh(name);
      const { installation, page } = await installed(site);
      const lose = await withholdAnswer(page);
      await interruptUpload(installation, () => submit(page, name, file));
      const recovered = await watch(page);
      lose();
      await page.getByRole("button", { name: "Notifications" }).click();
      await expect(taskOf(page, name).getByText("Waiting", { exact: true })).toBeVisible();
      await page.getByRole("button", { name: "Notifications" }).click();
      await resume(installation.home, ["backend"]);

      await meanwhile(page, name, file);

      await page.getByRole("button", { name: "Notifications" }).click();
      await expect(taskOf(page, name).getByText("completed", { exact: true }).first()).toBeVisible(
        RECOVERY,
      );
      await expect(modelCard(page, name)).toHaveCount(1);
      await expect(page.getByText(unfinished)).toHaveCount(0, RECOVERY);
      await expectOneModel(page, name, file);
      await recovered();
    });
});
