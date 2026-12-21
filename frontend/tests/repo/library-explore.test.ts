/** A seed must remain replayable and unrelated failures must not produce a proposal. */
import { describe, expect, it } from "vitest";
import { confirmReopening, journey, parseSeed, type Outcome } from "../../scripts/library-journey";

describe("Library exploration", () => {
  it.each(["", "-1", "1.5", "00", "1e6", "4294967296", "1\n"])(
    "rejects invalid seed %j",
    (value) => {
      expect(() => parseSeed(value)).toThrow("unsigned 32-bit seed");
    },
  );
  it.each([0, 4294967295])("accepts boundary %i", (seed) => {
    expect(parseSeed(String(seed))).toBe(seed);
  });
  it("replays the same history with the same network delay", () => {
    expect(journey(158, false)).toEqual({
      delay: 160,
      actions: [
        "history-root",
        "reload-root",
        "link",
        "cancel",
        "reload",
        "reload",
        "back",
        "forward",
      ],
    });
  });
  it("removes unrelated history while keeping the original latency", () => {
    expect(journey(158, true)).toEqual({ delay: 160, actions: ["link", "cancel", "reload"] });
  });
  it("requires three fresh reproductions", async () => {
    let calls = 0;
    expect(
      await confirmReopening(async () => {
        calls++;
        return "reopened";
      }),
    ).toBe(true);
    expect(calls).toBe(3);
  });
  it.each<Outcome>(["other", "passed"])("stops on an inconsistent result of %s", async (result) => {
    let calls = 0;
    expect(await confirmReopening(async () => (++calls === 1 ? "reopened" : result))).toBe(false);
    expect(calls).toBe(2);
  });
});
