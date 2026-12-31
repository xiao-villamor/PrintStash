import { requireRunningServices } from "../../../scripts/library-journey";
import { test } from "../helpers";
import { printerFirmware } from "../library-inspector";

/** A stopped service or browser must never be reported as a product defect. */
export function probeServicesOnFailure() {
  test.afterEach("probe services", async ({ browser, request }, info) => {
    if (info.status === info.expectedStatus) return;
    await requireRunningServices(browser, [
      async () => (await request.get("/api/v1/health", { timeout: 5000 })).ok(),
      async () => Boolean(await printerFirmware(request)),
    ]);
  });
}
