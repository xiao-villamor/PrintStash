/** One object of many comes loose: the operator skips it, and the print goes on without it. */
import { expect, test } from "../installations/fixtures";
import { openWorkshop, printing } from "./workshop";

const FILE = "sixty-drawer-clips.gcode";
const LOOSE = "DRAWER_CLIP_FOR_THE_SECOND_SHELF_OF_THE_WORKSHOP_37";
const CLIPS = Array.from(
  { length: 60 },
  (_, index) => `drawer_clip_for_the_second_shelf_of_the_workshop_${index + 1}`,
);

async function skippedByPrinter(emulator: string): Promise<string[]> {
  const response = await fetch(`${emulator}/printer/objects/query?exclude_object`);
  expect(response.status).toBe(200);
  const { result } = await response.json();
  return result.status.exclude_object.excluded_objects;
}

test.describe("Skipping an object of the running print", () => {
  test("leaves out the one object of many that came loose", async ({ site }, info) => {
    const { installation, page, printer } = await openWorkshop(site, [
      "--controls",
      "--print-seconds=3600",
      "--total-seconds=3600",
    ]);
    const { emulator } = installation;
    const named = await page.request.post(`${emulator}/emulator/objects`, { data: CLIPS });
    expect(named.status(), await named.text()).toBe(200);
    const started = await page.request.post(`${emulator}/emulator/start`, {
      params: { filename: FILE },
    });
    expect(started.status(), await started.text()).toBe(200);

    await page.goto(`/printers/${printer.id}`);
    const job = page.getByRole("region", { name: "Current job" });
    await job.getByRole("button", { name: "Skip object", exact: true }).click();
    const list = page.getByRole("dialog", { name: "Skip an object", exact: true });
    await expect(list.getByRole("radio")).toHaveCount(60);
    const loose = list.getByRole("radio", { name: new RegExp(`^${LOOSE}\\b`) });
    await loose.click();
    await list.getByRole("button", { name: "Skip…", exact: true }).click();

    const question = page.getByRole("dialog", { name: `Skip “${LOOSE}”?`, exact: true });
    await expect(question.getByText("This cannot be undone.")).toBeVisible();
    expect(await skippedByPrinter(emulator)).toEqual([]);
    await question.getByRole("button", { name: "Skip object", exact: true }).click();

    await expect(list.getByText("Object skipped", { exact: true })).toBeVisible();
    await expect(loose).toBeDisabled();
    await expect(loose).toHaveAccessibleName(new RegExp(`^${LOOSE} Skipped\\b`));
    await expect(list.getByRole("radio", { disabled: true })).toHaveCount(1);
    await page.screenshot({ path: info.outputPath("skipped.png") });
    await list.getByRole("button", { name: "Close", exact: true }).last().click();
    await expect(job.getByText("1 of 60 objects skipped", { exact: true })).toBeVisible();
    expect(await skippedByPrinter(emulator)).toEqual([LOOSE]);

    await page.reload();
    await expect(job.getByText("1 of 60 objects skipped", { exact: true })).toBeVisible();
    expect(await printing({ installation, page, printer })).toEqual({
      state: "printing",
      filename: FILE,
    });
  });
});
