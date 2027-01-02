/** How a lot names its prints and explains what they lack. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import type { CostLotCandidate, LotAttemptEvidence } from "@/lib/api/cost-lots";
import {
  attemptFacts,
  missingText,
  printNames,
  quantity,
  reason,
  stateText,
  stateTone,
} from "../format";
import { lotText } from "../text";

const candidate: CostLotCandidate = {
  id: 3,
  historical_job_id: 12,
  ordinal: 1,
  model_id: 9,
  model_name: "Bracket",
  remote_filename: "queue/bracket.gcode",
  printer_id: 8,
  printer_name: "Voron",
  state: "completed",
  outcome_unknown: false,
  finished_at: null,
  build_id: null,
};

describe("printNames", () => {
  it("names the file without its folder", () => {
    expect(printNames(candidate)).toEqual({
      file: "bracket.gcode",
      model: "Bracket",
      printer: "Voron",
    });
  });

  it("describes a print from outside the library", () => {
    expect(printNames({ file_name: "", model_name: null, printer_name: null })).toEqual({
      file: lotText("untitledPrint"),
      model: lotText("externalModel"),
      printer: null,
    });
  });
});

describe("attemptFacts", () => {
  it("leaves out what the print never recorded", () => {
    expect(attemptFacts(candidate)).toBe(`${lotText("modelUnavailable")} · Completed`);
  });

  it("adds every recorded fact about the print", () => {
    const evidence: LotAttemptEvidence = {
      attempt_id: 3,
      historical_job_id: 12,
      ordinal: 1,
      model_id: 9,
      file_id: 4,
      printer_id: 8,
      plate_index: 2,
      state: "failed",
      outcome_unknown: false,
      started_at: null,
      finished_at: null,
    };

    expect(attemptFacts(evidence, printNames(candidate))).toBe(
      `Bracket · Voron · Failed · ${lotText("plate", { plate: 2 })}`,
    );
  });

  it("shows a state it has no name for as the server wrote it", () => {
    expect(attemptFacts({ ...candidate, state: "requeued" })).toMatch(/· requeued$/);
  });
});

describe("lot messages", () => {
  it("keeps an unknown quantity unknown", () => {
    expect(quantity(null)).toBe(lotText("unavailable"));
    expect(quantity(0)).toBe("0");
  });

  it("falls back to a general message for a code it does not know", () => {
    expect(reason("cost_lot_not_draft")).toBe(lotText("notDraft"));
    expect(reason("future_code")).toBe(lotText("writeFailed"));
    expect(missingText("future_code")).toBe(lotText("missing"));
  });

  it("explains a material review as it reads on the print", () => {
    expect(missingText("material_review")).toMatch(/Review the quantity, rate, and currency/);
  });

  it.each([
    ["completed", "success"],
    ["failed", "destructive"],
    ["cancelled", "warning"],
    ["printing", "neutral"],
  ])("tones %s as %s", (state, tone) => {
    expect(stateTone({ state, outcome_unknown: false })).toBe(tone);
  });

  it("does not call a print with an unexplained end failed", () => {
    const unexplained = { state: "failed", outcome_unknown: true };
    expect(stateText(unexplained)).toBe("Print outcome unknown");
    expect(stateTone(unexplained)).toBe("neutral");
  });
});
