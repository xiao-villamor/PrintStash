import { SERVICES_DOWN } from "../../../scripts/library-journey";
import { test } from "../helpers";
import { printerFirmware } from "../library-inspector";

/** A stopped service must never be reported as a product defect. */
export function probeServicesOnFailure() {
  test.afterEach("probe services", async ({ request }, info) => {
    if (info.status === info.expectedStatus) return;
    const responding = await Promise.all([
      request.get("/api/v1/health", { timeout: 5000 }).then((response) => response.ok()),
      printerFirmware(request),
    ]).then(
      ([healthy]) => healthy,
      () => false,
    );
    if (!responding) throw new Error(SERVICES_DOWN);
  });
}
