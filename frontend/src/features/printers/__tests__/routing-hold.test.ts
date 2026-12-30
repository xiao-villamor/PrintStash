/** One name for what keeps the queue off a printer, and the words for who stopped it. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { drainReasonText, routingHold } from "@/features/printers/routing-hold";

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

describe("drainReasonText", () => {
  it.each([
    [null, "Soft drain active"],
    ["Manual soft drain", "Manual soft drain"],
    ["Operator hold after job 7", /7/],
    ["bambu_commands_unauthorized", /Developer Mode/],
    ["belt is loose", "belt is loose"],
  ])("puts %s in words", (reason, words) => {
    expect(drainReasonText(reason)).toMatch(words);
  });
});
