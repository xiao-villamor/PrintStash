/*
 * Where a Revision was printed, as its facts list shows it.
 *
 * A Revision printed many times on several machines must stay readable: one
 * line for each printer, whatever mix of outcomes it has, and a person's
 * answer about a print counts before what the printer reported.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RevisionResults } from "@/components/model-detail/revision-results";
import { renderApp } from "@/test-support/render";
import type { ModelPrintJobRead } from "@/types";

function aPrintJob(over: Partial<ModelPrintJobRead> = {}): ModelPrintJobRead {
  return {
    id: 30,
    printer_id: 4,
    printer_name: "Rack 1",
    file_id: 20,
    remote_filename: "part.gcode",
    source: "printer",
    external_display_name: null,
    artifact_evidence: "vault",
    gcode_revision_number: 1,
    revision_label: null,
    state: "completed",
    failure_category: null,
    material_type: null,
    error: null,
    fault: null,
    filament_used_g: null,
    actual_duration_s: null,
    filament_cost: null,
    spool_id: null,
    spool_name: null,
    planned_spools: [],
    reported_spools: [],
    plate_index: null,
    batch_id: null,
    finish_photo_id: null,
    review: null,
    can_review: false,
    is_print: true,
    started_at: null,
    finished_at: null,
    created_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

function lines(jobs: ModelPrintJobRead[], locale?: "de") {
  renderApp(<RevisionResults fileId={20} jobs={jobs} />, { locale });
  return within(screen.getByRole("list"))
    .getAllByRole("listitem")
    .map((line) => [...line.children].map((cell) => cell.textContent?.replaceAll("\u00a0", " ")));
}

describe("RevisionResults", () => {
  it("gives each printer one line in the order people number them", () => {
    expect(
      lines([
        aPrintJob({ printer_name: "Rack 10" }),
        aPrintJob({ printer_name: "Rack 2", state: "queued" }),
        aPrintJob({ printer_name: "Rack 2", state: "cancelled" }),
        aPrintJob({ printer_name: "Rack 2", state: "failed" }),
        aPrintJob({ printer_name: "Rack 2" }),
        aPrintJob({ printer_name: "Rack 2" }),
      ]),
    ).toEqual([
      ["Rack 2", "2 good", "1 failed · 1 cancelled · 1 queued"],
      ["Rack 10", "1 good", ""],
    ]);
  });

  it("counts a person's answer before the printer's report", () => {
    const review = { failure_category: null, reviewed_at: "2026-01-01T00:00:00Z" };
    expect(
      lines([
        aPrintJob({ state: "completed", review: { ...review, verdict: "bad" } }),
        aPrintJob({ state: "cancelled", review: { ...review, verdict: "good" } }),
        aPrintJob({ state: "cancelled", review: { ...review, verdict: "bad" } }),
      ]),
    ).toEqual([["Rack 1", "1 good", "1 failed · 1 cancelled"]]);
  });

  it("keeps the capitals a translated state needs", () => {
    expect(lines([aPrintJob({ state: "queued" })], "de")).toEqual([
      ["Rack 1", "", "1 in der Warteschlange"],
    ]);
  });

  it("ignores the prints of other revisions", () => {
    renderApp(<RevisionResults fileId={20} jobs={[aPrintJob({ file_id: 21 })]} />);

    expect(screen.getByText("No recorded prints")).toBeVisible();
  });

  it("does not claim a count it could not read", () => {
    renderApp(<RevisionResults fileId={20} jobs={null} />);

    expect(screen.getByText("Not recorded")).toBeVisible();
  });
});
