/** A mismatch proof belongs to the exact printers in a compatibility response. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { reviewedMismatches } from "@/features/printers/compatibility-confirmation";
import type { CompatibilityRead } from "@/types";

const mismatch = {
  printer_id: 7,
  verdict: "mismatch",
  reasons: ["nozzle_diameter_mismatch"],
  missing_materials: [],
  color_advisories: [],
  compatibility_confirmation: "a".repeat(64),
} as const;

describe("reviewedMismatches", () => {
  const row: CompatibilityRead["printers"][number] = {
    ...mismatch,
    reasons: [...mismatch.reasons],
    missing_materials: [],
    color_advisories: [],
  };
  const report: CompatibilityRead = {
    file_id: 42,
    requirements: [],
    nozzle_diameter_mm: null,
    printers: [row],
  };

  it.each([
    { label: "wrong file", result: { ...report, file_id: 99 } },
    { label: "wrong printer", result: { ...report, printers: [{ ...row, printer_id: 8 }] } },
    { label: "duplicate printer", result: { ...report, printers: [row, row] } },
    {
      label: "missing token",
      result: { ...report, printers: [{ ...row, compatibility_confirmation: undefined }] },
    },
    {
      label: "malformed token",
      result: { ...report, printers: [{ ...row, compatibility_confirmation: "A".repeat(64) }] },
    },
  ])("rejects a report with $label", ({ result }) => {
    expect(reviewedMismatches(result, 42, [7])).toBeNull();
  });

  it("omits a confirmation for a printer with unknown physical state", () => {
    expect(
      reviewedMismatches({ ...report, printers: [{ ...row, verdict: "unknown" }] }, 42, [7]),
    ).toEqual([]);
  });
});
