/*
 * Spoolman failures arrive as a closed reason plus an optional HTTP status, never
 * Spoolman's own response text. Each known reason must read as a sentence, an
 * unknown one must still say Spoolman is unavailable, and failures that are not
 * Spoolman's must keep the shared error messages.
 */
import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/errors";
import { spoolmanErrorMessage, spoolmanFailureMessage } from "@/lib/spoolman-failures";

function refusal(status: number, detail: string | Record<string, string | number>): ApiError {
  return new ApiError(status, String(status), JSON.stringify({ detail }));
}

describe("spoolmanFailureMessage", () => {
  it.each([
    ["disabled", null, "Spoolman is turned off."],
    ["not_configured", null, "Spoolman's address isn't set."],
    ["timeout", null, "Spoolman didn't answer in time."],
    ["unreachable", null, "Couldn't connect to Spoolman. Check the address and that it's running."],
    ["transport", null, "The connection to Spoolman failed."],
    ["http", 401, "Spoolman answered HTTP 401."],
    ["http", null, "Spoolman refused the request."],
  ] as const)("explains %s (%s)", (failure, status, message) => {
    expect(spoolmanFailureMessage(failure, status)).toBe(message);
  });
});

describe("spoolmanErrorMessage", () => {
  it("names the reason the server gave", () => {
    const error = refusal(503, {
      code: "spoolman_unavailable",
      reason: "http",
      http_status: 502,
    });

    expect(spoolmanErrorMessage(error)).toBe("Spoolman answered HTTP 502.");
  });

  it("says Spoolman is unavailable when the reason is one it does not know", () => {
    const error = refusal(503, { code: "spoolman_unavailable", reason: "solar_flare" });

    expect(spoolmanErrorMessage(error)).toBe("Spoolman is unavailable right now.");
  });

  it("leaves any other failure to the shared messages", () => {
    expect(spoolmanErrorMessage(refusal(403, "admin_required"))).toBe(
      spoolmanErrorMessage(new ApiError(403, "admin_required", "")),
    );
    expect(spoolmanErrorMessage(refusal(403, "admin_required"))).not.toBe(
      "Spoolman is unavailable right now.",
    );
  });
});
