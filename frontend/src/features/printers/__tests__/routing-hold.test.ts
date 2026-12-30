/** One name for what keeps the queue off a printer, and the words for who stopped it. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  blockedReasonText,
  drainReasonText,
  routingHold,
  waitingForPrinter,
} from "@/features/printers/routing-hold";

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

describe("waitingForPrinter", () => {
  it.each([
    ["offline", "Offline. Prints when it is back"],
    ["printing", "Another print is running"],
    ["paused", "Another print is running"],
  ])("names a printer that is %s and says why it cannot print yet", (status, detail) => {
    expect(waitingForPrinter("printer_unavailable", { name: "Rack 4", status })).toEqual({
      title: "Waiting for Rack 4",
      detail,
    });
  });

  it.each([
    ["the printer is ready", "printer_unavailable", { name: "Rack 4", status: "ready" }],
    ["no printer is assigned", "printer_unavailable", undefined],
    ["something else holds the job", "bed_release_required", { name: "Rack 4", status: "offline" }],
    ["nothing holds the job", null, { name: "Rack 4", status: "offline" }],
  ])("names no printer when %s", (_, reason, printer) => {
    expect(waitingForPrinter(reason, printer)).toBeNull();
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
