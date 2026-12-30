/** One name for what keeps the queue off a printer, and the words for who stopped it. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { blockedReasonText, drainReasonText, routingHold } from "@/features/printers/routing-hold";

describe("routingHold", () => {
  it.each([
    [{}, null],
    [{ drain_mode: true }, "No new jobs"],
    [{ drain_mode: true, pending_operator_release: true }, "Remove the finished part"],
    [{ drain_mode: true, pending_operator_release: true, maintenance: true }, "Maintenance"],
  ])("names %j by what a person does first", (printer, name) => {
    expect(routingHold(printer)).toBe(name);
  });
});

describe("blockedReasonText", () => {
  it.each([
    ["printer_unavailable", "offline", "Waiting for the printer to come back online"],
    ["printer_unavailable", "printing", "Waiting for the current print to end"],
    ["printer_unavailable", "paused", "Waiting for the current print to end"],
    ["printer_unavailable", undefined, "Waiting for the printer to accept work"],
    ["bed_release_required", "offline", "Waiting for someone to release the bed"],
  ] as const)("puts %s of a printer that is %s in words", (reason, status, words) => {
    expect(blockedReasonText(reason, status)).toBe(words);
  });
});

describe("drainReasonText", () => {
  it.each([
    [null, "No new jobs"],
    ["Manual soft drain", "Someone stopped new jobs here"],
    ["Operator hold after job 7", /7/],
    ["bambu_commands_unauthorized", /Developer Mode/],
    ["belt is loose", "belt is loose"],
  ])("puts %s in words", (reason, words) => {
    expect(drainReasonText(reason)).toMatch(words);
  });
});
