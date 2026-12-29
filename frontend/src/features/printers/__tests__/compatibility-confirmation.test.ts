/** A mismatch proof belongs to the exact printers in a compatibility response. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import {
  mismatchReviewCopy,
  mismatchReviewFacts,
  otherMachine,
  reviewedMismatches,
} from "@/features/printers/compatibility-confirmation";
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

describe("a file sliced for another machine", () => {
  const report: CompatibilityRead = {
    file_id: 42,
    sliced_for: "Bambu Lab X1 Carbon",
    requirements: [],
    nozzle_diameter_mm: null,
    printers: [
      {
        ...mismatch,
        reasons: ["sliced_for_other_machine", "nozzle_diameter_mismatch"],
        missing_materials: [],
        color_advisories: [],
      },
    ],
  };
  const reviewed = reviewedMismatches(report, 42, [7]) ?? [];

  it("names the machine in the question", () => {
    expect(mismatchReviewCopy(reviewed).title).toBe("Print a file sliced for Bambu Lab X1 Carbon?");
  });

  it("names the machine beside the printer it would go to", () => {
    expect(mismatchReviewFacts("Revision 1", null, reviewed, () => "Workshop A1")).toEqual([
      { key: "revision", text: "Revision 1" },
      { key: 7, text: "Workshop A1 · Sliced for Bambu Lab X1 Carbon · Nozzle" },
    ]);
  });

  it.each([
    { label: "only the nozzle differs", reasons: ["nozzle_diameter_mismatch"] },
    { label: "nothing is known", reasons: [] },
  ])("asks about the material as before when $label", ({ reasons }) => {
    const other = { ...report, printers: [{ ...report.printers[0], reasons }] };

    expect(otherMachine(other)).toBeNull();
    expect(mismatchReviewCopy(reviewedMismatches(other, 42, [7]) ?? []).title).toBe(
      "Print with a known material mismatch?",
    );
  });
});
