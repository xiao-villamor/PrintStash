/** What the bed screen says and offers follows from what the printer and the queue report. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { aFleetRow, aPrintJob, FROZEN_NOW } from "@/test-support/factories";
import { bedView, nextPrint } from "../view";

const ended = aPrintJob({
  id: 5,
  printer_id: 1,
  state: "completed",
  operator_gate_state: "pending",
});

describe("bedView", () => {
  it("asks about every print whose bed nobody confirmed", () => {
    const older = { ...ended, id: 4 };

    expect(bedView(aFleetRow(), [ended, older])).toEqual({
      kind: "waiting",
      prints: [ended, older],
    });
  });

  it("asks while the printer is switched off", () => {
    expect(bedView(aFleetRow({ status: "offline" }), [ended]).kind).toBe("waiting");
  });

  it.each([
    { label: "another printer's bed", job: { ...ended, printer_id: 2 } },
    { label: "a released bed", job: { ...ended, operator_gate_state: "released" as const } },
    { label: "a held bed", job: { ...ended, operator_gate_state: "held" as const } },
    { label: "a queued print", job: aPrintJob({ printer_id: 1 }) },
  ])("asks nothing about $label", ({ job }) => {
    expect(bedView(aFleetRow(), [job])).toEqual({ kind: "free" });
  });

  it.each([
    { status: "printing", current_job_id: null, reported: "printing" },
    { status: "paused", current_job_id: 6, reported: "paused" },
    { status: "ready", current_job_id: 6, reported: "printing" },
    { status: "offline", current_job_id: 6, reported: "silent" },
  ])("asks nothing while the printer is $status with print $current_job_id", (row) => {
    const { reported, ...reading } = row;

    expect(bedView(aFleetRow(reading), [ended])).toEqual({ kind: "busy", reported });
  });
});

describe("nextPrint", () => {
  const next = { next_job_id: 9, next_job_name: "Hinge" };
  const queued = aPrintJob({ id: 9, printer_id: 1 });

  it("names the print that starts next", () => {
    expect(nextPrint(aFleetRow(next), [queued])).toEqual({ kind: "ready", name: "Hinge" });
  });

  it("says when nothing is queued", () => {
    expect(nextPrint(aFleetRow(), [])).toEqual({ kind: "none" });
  });

  it.each([
    { row: { drain_mode: true, maintenance: true }, kind: "drained" },
    { row: { maintenance: true }, kind: "maintenance" },
  ])("says that the printer is $kind before it names a print", ({ row, kind }) => {
    expect(nextPrint(aFleetRow({ ...next, ...row }), [queued])).toEqual({ kind });
  });

  it.each(["offline", "error"] as const)("says that an %s printer starts nothing yet", (status) => {
    expect(nextPrint(aFleetRow({ ...next, status }), [queued])).toEqual({
      kind: status,
      name: "Hinge",
    });
  });

  it("gives the hour of a scheduled print", () => {
    expect(nextPrint(aFleetRow({ ...next, next_start_at: FROZEN_NOW }), [queued])).toEqual({
      kind: "scheduled",
      name: "Hinge",
      at: FROZEN_NOW,
    });
  });

  it("gives the reason a held print does not start", () => {
    const held = { ...queued, hold_reason: "feed_slot_empty" };

    expect(nextPrint(aFleetRow(next), [held])).toEqual({
      kind: "held",
      name: "Hinge",
      code: "feed_slot_empty",
    });
  });

  it("gives the reason the queue passes over a print", () => {
    const blocked = { ...queued, blocked_reason: "kept_for_scheduled_print" };

    expect(nextPrint(aFleetRow(next), [blocked])).toEqual({
      kind: "blocked",
      name: "Hinge",
      code: "kept_for_scheduled_print",
    });
  });

  it.each(["bed_release_required", "printer_unavailable"])(
    "leaves out %s, which the confirmation settles",
    (blocked_reason) => {
      expect(nextPrint(aFleetRow(next), [{ ...queued, blocked_reason }]).kind).toBe("ready");
    },
  );
});
