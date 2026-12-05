/** Manual choices agree with the point limits on the UTC axis. */

import { describe, expect, it } from "vitest";
import { supportsTelemetryStep } from "@/features/printers/telemetry-options";

describe("supportsTelemetryStep", () => {
  it.each([
    [145_000, false],
    [146_000, true],
    [10_000_000, true],
    [10_000_001, false],
  ])("validates a five-second step for %i milliseconds", (end, accepted) => {
    expect(supportsTelemetryStep("5s", 0, end)).toBe(accepted);
  });
});
