/** A printer that needs its bed released prints one queued job, and the next one after that. */
import { setTimeout as pause } from "node:timers/promises";
import { connectPrinter } from "../observer/printer";
import { sha256 } from "../observer/api";
import { gcodeFor, openModelPage, uploadGcodeModel } from "../util";
import { expect, test } from "./workflow";

type Job = { state: string; operator_gate_state: string; blocked_reason: string | null };
const LONGER_THAN_A_WOKEN_DISPATCH_MS = 5_000;
const START = /^POST \/printer\/print\/start/;

test.describe("print", () => {
  test("waits for the bed to be released before the next job", async ({ workflow }) => {
    const received = await connectPrinter(workflow.installation);
    workflow.expectProblem(
      /^GET \/api\/v1\/printers\/\d+\/heater-history$/,
      "the emulator keeps no temperature history",
    );
    const name = `print-${workflow.run}`;
    const printer = `emulated-${workflow.run}`;
    const page = await workflow.signIn(workflow.admin);
    const printers = await workflow.read(page, "printers");
    const names = printers.map((one: { name: string }) => one.name);
    expect(names, "This workflow needs an installation without printers. Reset it.").toEqual([]);
    await workflow.step(page, "Upload a G-code file", () => uploadGcodeModel(page, name));

    await workflow.step(page, "Add the emulated printer", async () => {
      await page.goto("/printers");
      await page.getByRole("button", { name: "Add printer" }).click();
      const setup = page.getByRole("dialog", { name: "Add printer", exact: true });
      await setup.getByLabel("Printer name", { exact: true }).fill(printer);
      await setup
        .getByRole("textbox", { name: "Moonraker URL", exact: true })
        .fill(workflow.installation.emulator);
      await setup.getByRole("button", { name: "Add printer" }).click();
      await page.getByRole("link", { name: printer, exact: true }).click();
      await expect(page).toHaveURL(/\/printers\/\d+$/);
    });

    await workflow.step(page, "Require the release of its bed", async () => {
      await page.getByRole("tab", { name: "Settings", exact: true }).click();
      await page.getByRole("switch", { name: "Require operator release" }).click();
      await page.getByRole("button", { name: "Save changes", exact: true }).click();
      await expect(page.getByText("Saved", { exact: true })).toBeVisible();
    });

    const queue = async () => {
      await page.goto("/?type=all");
      await openModelPage(page, name);
      await page.getByRole("tab", { name: /^Print/ }).click();
      await page.getByRole("button", { name: "Prepare print", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Prepare print", exact: true });
      await dialog.getByRole("radio", { name: "Add to queue", exact: true }).click();
      await dialog.getByRole("button", { name: "Printer", exact: true }).click();
      await page.getByRole("option", { name: new RegExp(`^${printer}\\b`) }).click();
      const [created] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.url().endsWith("/api/v1/fleet/queue") &&
            response.request().method() === "POST",
        ),
        dialog.getByRole("button", { name: "Add to queue", exact: true }).click(),
      ]);
      expect(created.status()).toBe(201);
      await expect(dialog).toHaveCount(0);
      const { id }: { id: number } = await created.json();
      return id;
    };
    const jobOf = async (id: number): Promise<Job> => {
      const jobs: (Job & { id: number })[] = await workflow.read(page, "fleet/queue");
      const job = jobs.find((one) => one.id === id);
      if (!job) throw new Error(`The queue does not list job ${id}`);
      const { state, operator_gate_state, blocked_reason } = job;
      return { state, operator_gate_state, blocked_reason };
    };
    const starts = async () =>
      (await received.read()).commands.filter((line) => START.test(line)).length;
    const look = async (moment: string) =>
      workflow.fact(moment, { first: await jobOf(first), second: await jobOf(second) });

    let first = 0;
    let second = 0;
    await workflow.step(page, "Queue the file", async () => {
      first = await queue();
    });

    const recent = page.getByRole("region", { name: "Recent print jobs" });
    const release = (id: number) =>
      recent
        .getByText(new RegExp(`^#${id} ·`))
        .locator("xpath=ancestor::*[.//button][1]")
        .getByRole("button", { name: "Release", exact: true });
    const openRecent = async () => {
      await page.goto("/printers?tab=queue");
      await page.getByRole("button", { name: "Recent", exact: true }).click();
    };
    await workflow.step(page, "Watch the first job finish", async () => {
      await openRecent();
      await expect(release(first)).toBeVisible({ timeout: 60_000 });
    });
    await workflow.step(page, "Queue it again and see it wait for the bed", async () => {
      second = await queue();
      await openRecent();
      const deadline = performance.now() + LONGER_THAN_A_WOKEN_DISPATCH_MS;
      while ((await jobOf(second)).state === "queued" && performance.now() < deadline)
        await pause(250);
      await look("jobs while the bed waits");
      workflow.fact("prints started before the release", await starts());
      expect((await jobOf(first)).operator_gate_state).toBe("pending");
      expect((await jobOf(second)).state).toBe("queued");
      expect(await starts()).toBe(1);
      await expect(page.getByText("Operator release required").first()).toBeVisible();
    });

    await workflow.step(page, "Release the bed", async () => {
      await release(first).click();
      await expect.poll(async () => (await jobOf(first)).operator_gate_state).toBe("released");
      await expect(release(first)).toHaveCount(0);
    });
    await workflow.step(page, "Watch the second job finish", async () => {
      const state = async () => (await jobOf(second)).state;
      try {
        await expect.poll(state, { timeout: 60_000 }).toBe("completed");
      } finally {
        await look("jobs after the release");
        workflow.fact("prints started in the end", await starts());
      }
      await expect(release(second)).toBeVisible({ timeout: 30_000 });
    });
    expect(await starts()).toBe(2);
    const { files } = await received.read();
    workflow.fact("files on the printer", files);
    expect(files.map(({ sha256 }) => sha256)).toEqual([sha256(Buffer.from(gcodeFor(name)))]);
  });
});
