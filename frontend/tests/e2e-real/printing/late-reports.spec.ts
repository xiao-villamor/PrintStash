/** A printer that reports badly, or loses power, never gets a print the operator did not clear. */
import type { PrintJobRead } from "@/types";
import type { ReportFault } from "./workshop";
import { resume, stop } from "../harness/installation";
import { expect, test } from "../installations/fixtures";
import {
  commands,
  enqueue,
  enqueueUntilConsidered,
  importPlate,
  job,
  jobs,
  openWorkshop,
  printerStatus,
  printing,
  recentRow,
  sent,
} from "./workshop";

const BAD_REPORTS: { name: string; faults: ReportFault[]; known: boolean }[] = [
  { name: "late repeated", faults: ["late", "repeated"], known: true },
  { name: "swapped", faults: ["out-of-order"], known: false },
];

test.describe("Late reports", () => {
  for (const { name, faults, known } of BAD_REPORTS)
    test(`${name} reports start the next print only on a released bed`, async ({ site }) => {
      const ended = {
        operator_gate_state: "pending",
        ...(known && { state: "completed", error: null }),
      };
      const shop = await openWorkshop(
        site,
        ["--print-seconds=4", ...faults.map((fault) => `--report-fault=${fault}`)],
        { operator_release_required: true },
      );
      const first = await enqueue(shop, await importPlate(shop.page, "first-plate"));
      const second = await enqueue(shop, await importPlate(shop.page, "second-plate"));
      const spare = await importPlate(shop.page, "spare-plate");

      await expect.poll(() => job(shop, first.id), { timeout: 60_000 }).toMatchObject(ended);
      await expect.poll(async () => (await printing(shop)).state).toBe("complete");
      await expect.poll(() => printerStatus(shop)).toBe("ready");
      await enqueueUntilConsidered(shop, spare);
      expect(commands(shop)).toEqual(sent(first.remote_filename));

      const release = shop.page.getByRole("button", { name: /^Release( only)?$/ });
      const finished = async (print: PrintJobRead, plate: string) => {
        const row = await recentRow(shop, print);
        return known
          ? row
          : shop.page
              .getByRole("region", { name: "Recent print jobs" })
              .locator(".queue-register-row")
              .filter({ hasText: plate, has: release });
      };
      await (
        await finished(first, "first-plate")
      )
        .getByRole("button", { name: /^Release( only)?$/ })
        .click();
      await expect.poll(() => job(shop, second.id), { timeout: 75_000 }).toMatchObject(ended);
      expect(commands(shop)).toEqual(sent(first.remote_filename, second.remote_filename));

      const last = await finished(second, "second-plate");
      await expect(last.getByRole("button", { name: /^Release( only)?$/ })).toBeVisible();
      if (known)
        expect((await jobs(shop)).filter((entry) => entry.state !== "queued")).toHaveLength(2);
    });

  test("a print cut short by a power loss keeps the next one off the bed", async ({ site }) => {
    const shop = await openWorkshop(site, ["--print-seconds=20"], {
      operator_release_required: true,
    });
    const first = await enqueue(shop, await importPlate(shop.page, "first-plate"));
    const second = await enqueue(shop, await importPlate(shop.page, "second-plate"));
    const spare = await importPlate(shop.page, "spare-plate");
    await expect
      .poll(async () => (await job(shop, first.id)).state, { timeout: 30_000 })
      .toBe("printing");

    await stop(shop.installation.home, ["emulator"]);
    await expect.poll(() => printerStatus(shop), { timeout: 60_000 }).toBe("offline");
    await resume(shop.installation.home, ["emulator"]);
    await expect.poll(() => printerStatus(shop), { timeout: 60_000 }).toBe("ready");
    expect((await printing(shop)).state).toBe("standby");

    await expect
      .poll(() => job(shop, first.id), { timeout: 30_000 })
      .toMatchObject({
        state: "failed",
        error: "provider_job_disappeared",
        operator_gate_state: "pending",
      });
    await enqueueUntilConsidered(shop, spare);
    expect(commands(shop)).toEqual(sent(first.remote_filename));

    const row = await recentRow(shop, first);
    await expect(row).toContainText("Print outcome unknown");
    await row.getByRole("button", { name: "Release only", exact: true }).click();
    await expect
      .poll(() => commands(shop), { timeout: 45_000 })
      .toEqual(sent(first.remote_filename, second.remote_filename));
    expect((await jobs(shop)).filter((entry) => entry.state !== "queued")).toHaveLength(2);
  });
});
