/** A failed connection test tells the owner what to do, and shows the code only when it cannot. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { connectionProblem } from "@/features/printers/discovery";
import type { ObservedText } from "@/features/printers/observed/text";

const explain: ObservedText = (key) => key;

describe("connectionProblem", () => {
  it("explains what to do about a serial of another printer", () => {
    expect(connectionProblem("bambu_serial_mismatch", "bambu_lan", explain)).toBe(
      "remedy.bambu_serial_mismatch",
    );
  });

  it("keeps the short text for a refused password", () => {
    expect(connectionProblem("provider_authentication_failed", "octoprint", explain)).toBe(
      "The printer refused this password or key.",
    );
  });

  it("shows a code without its own advice", () => {
    expect(connectionProblem("other", "moonraker", explain)).toBe(
      "PrintStash couldn’t connect to this printer (other).",
    );
  });

  it("shows the code while the advice has not arrived", () => {
    expect(connectionProblem("printer_port_closed", "moonraker", null)).toBe(
      "PrintStash couldn’t connect to this printer (printer_port_closed).",
    );
  });
});
