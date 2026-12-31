/*
 * `act` decides whether a workflow works for its user, and its evidence is what a reader
 * believes afterwards. A failure it hides, or a secret it writes, would reach a report.
 */
import { existsSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { basename, join } from "node:path";
import { expect, test } from "@playwright/test";
import { act } from "./act.ts";
import { diagnose, observe, start, type Installation } from "./installation.ts";
import { finish, session } from "./journey.ts";

const ADMIN = { username: "workflow-owner", password: "workflow-password" };
const { signal } = new AbortController();

type Step = { screenshot: string; passed: boolean };
type Evidence = {
  steps: Step[];
  browser: { user: string; unhandled: object[] }[];
  facts: Record<string, { files: object[] }>;
  library: { models: { name: string }[] };
  emulator: { commands: string[] };
};

const evidenceIn = (folder: string): Evidence =>
  JSON.parse(readFileSync(join(folder, "evidence.json"), "utf8"));

test.describe("act", { tag: "@pr-smoke" }, () => {
  test.describe.configure({ mode: "serial" });

  let scratch = "";
  let home = "";
  let healthy = "";
  let code: number;
  let installation: Installation;

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.beforeAll(async ({}, info) => {
    scratch = info.outputPath("scratch");
    home = join(scratch, "installation");
    healthy = join(scratch, "healthy");
    installation = await start(home, { admin: ADMIN });
    code = await act(home, { workflow: "upload", evidence: healthy, signal });
  });

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.afterAll(async ({}, info) => {
    try {
      await finish(home, info);
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  });

  test("leaves what its user saw beside what the installation says", () => {
    const { steps, browser, facts, library, emulator } = evidenceIn(healthy);

    expect(code).toBe(0);
    expect(steps.map(({ passed }) => passed)).toEqual(steps.map(() => true));
    expect(readdirSync(healthy).sort()).toEqual(
      [...steps.map(({ screenshot }) => screenshot), "evidence.json"].sort(),
    );
    expect(browser).toMatchObject([{ user: ADMIN.username, unhandled: [] }]);
    expect(facts.model.files).toHaveLength(1);
    expect(library.models).toHaveLength(1);
    expect(emulator.commands).toEqual([]);
  });

  test("writes no password or session in the evidence", () => {
    const text = readFileSync(join(healthy, "evidence.json"), "utf8");
    const { token } = JSON.parse(readFileSync(join(home, "installation.json"), "utf8"));

    expect(token).toBeTruthy();
    expect(text).not.toContain(token);
    expect(text).not.toContain(ADMIN.password);
    expect(text).not.toMatch(/eyJ[\w-]+\.|printstash_session=/);
  });

  test("observes again after its session ended", async () => {
    const record = join(home, "installation.json");
    const headers = { Authorization: `Bearer ${JSON.parse(readFileSync(record, "utf8")).token}` };
    const ended = await fetch(`${installation.api}/api/v1/auth/logout`, {
      method: "POST",
      headers,
    });
    expect(ended.ok).toBe(true);
    expect((await fetch(`${installation.api}/api/v1/auth/me`, { headers })).status).toBe(401);

    expect((await observe(home)).library?.models).toHaveLength(1);
  });

  test("fails with evidence when a workflow cannot be completed", async () => {
    const owner = await session(installation, ADMIN);
    await owner.send("printers", { name: "in-the-way", moonraker_url: installation.emulator });
    const evidence = join(scratch, "failed");

    expect(await act(home, { workflow: "print", evidence, signal })).toBe(1);
    expect(evidenceIn(evidence).steps).toMatchObject([{ passed: true }]);
  });

  for (const { title, request, reason } of [
    {
      title: "a workflow it does not have",
      request: () => ({ workflow: "fly", evidence: join(scratch, "new") }),
      reason: "No workflow fly. Choose one of: access, backup, organise, print, upload",
    },
    {
      title: "to replace earlier evidence",
      request: () => ({ workflow: "upload", evidence: healthy }),
      reason: "already holds evidence",
    },
    {
      title: "evidence that clean would delete",
      request: () => ({ workflow: "upload", evidence: join(home, "evidence") }),
      reason: "outside the installation",
    },
  ])
    test(`refuses ${title}`, async () => {
      await expect(act(home, { ...request(), signal })).rejects.toThrow(reason);
      expect(readdirSync(scratch)).not.toContain("new");
    });

  test("refuses an installation that is not ready", async () => {
    const [, emulator] = (await diagnose(home)).services;
    emulator.pids.forEach((pid) => process.kill(pid, "SIGKILL"));
    await expect.poll(async () => (await diagnose(home)).failing).toEqual(["emulator"]);
    const evidence = join(scratch, "unready");

    await expect(act(home, { workflow: "upload", evidence, signal })).rejects.toThrow(
      "emulator: gone",
    );
    expect(existsSync(evidence), basename(evidence)).toBe(false);
  });
});
