/** A seed must remain replayable and unrelated failures must not produce a proposal. */
import { describe, expect, it } from "vitest";
import {
  CHECKS,
  classify,
  confirmDefect,
  journey,
  parseSeed,
  printJourney,
  SERVICE_PROBE,
  type ExplorationReport,
  type Outcome,
} from "../../scripts/library-journey";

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
      await confirmDefect("reopened", ["link", "cancel", "reload"], async () => {
        calls++;
        return { outcome: "reopened", path: ["link", "cancel", "reload"] };
      }),
    ).toEqual(["link", "cancel", "reload"]);
    expect(calls).toBe(3);
  });
  it.each<Outcome>(["unclassified", "environment", "reselected", "passed"])(
    "stops on an inconsistent result of %s",
    async (result) => {
      let calls = 0;
      expect(
        await confirmDefect("reopened", ["reload"], async () => ({
          outcome: ++calls === 1 ? "reopened" : result,
          path: ["reload"],
        })),
      ).toBeNull();
      expect(calls).toBe(2);
    },
  );
});

describe("Print preparation exploration", () => {
  const seeds = Array.from({ length: 256 }, (_, seed) => seed);

  it("rejects a matching check reached at different actions", async () => {
    const actions = ["open", "choose-b-plate-2", "refresh"];
    let calls = 0;
    const path = await confirmDefect("reselected", actions, async () => ({
      outcome: "reselected",
      path: ++calls === 1 ? actions : actions.slice(0, 2),
    }));
    expect(path).toBeNull();
    expect(calls).toBe(2);
  });
  it("only retains a known prefix of the generated actions", async () => {
    const actions = ["open", "choose-b-plate-2", "refresh"];
    const replay = (path: string[]) =>
      confirmDefect("reselected", actions, async () => ({ outcome: "reselected", path }));
    expect(await replay(actions.slice(0, 2))).toEqual(actions.slice(0, 2));
    expect(await replay(["open", "unexpected title"])).toBeNull();
    expect(await replay([])).toBeNull();
  });
  it("replays the same print sequence with the same network delay", () => {
    expect(printJourney(7, false)).toEqual({
      delay: 60,
      actions: [
        "open",
        "choose-b-plate-2",
        "refresh",
        "replace-a",
        "refresh",
        "cancel-escape",
        "open",
        "choose-b-plate-1",
        "refresh",
        "send-double-enter",
      ],
    });
  });
  it("removes the optional refreshes while keeping the original latency", () => {
    expect(printJourney(7, true)).toEqual({
      delay: 60,
      actions: [
        "open",
        "choose-b-plate-2",
        "refresh",
        "replace-a",
        "cancel-escape",
        "open",
        "choose-b-plate-1",
        "send-double-enter",
      ],
    });
  });
  it("shares every required choice between both forms of a seed", () => {
    for (const seed of seeds) {
      const full = printJourney(seed, false);
      const minimal = printJourney(seed, true);
      expect(minimal.delay).toBe(full.delay);
      let from = 0;
      for (const action of minimal.actions.toReversed()) {
        const found = full.actions.toReversed().indexOf(action, from);
        expect(found, `seed ${seed}: ${action}`).toBeGreaterThanOrEqual(from);
        from = found + 1;
      }
    }
  });
  it("cancels every opening before the only send", () => {
    for (const seed of seeds) {
      const { actions } = printJourney(seed, false);
      const openings = actions.filter((action) => action === "open").length;
      const cancels = actions.filter((action) => action.startsWith("cancel-")).length;
      expect(cancels).toBe(openings - 1);
      expect(actions.findIndex((action) => action.startsWith("send-"))).toBe(actions.length - 1);
    }
  });
  it("never chooses a withdrawn revision", () => {
    for (const seed of seeds) {
      const { actions } = printJourney(seed, false);
      const gone = actions.findIndex((action) => action === "withdraw-b" || action === "replace-b");
      if (gone < 0) continue;
      expect(actions.slice(gone).some((action) => action.startsWith("choose-b"))).toBe(false);
    }
  });
  it("reaches every action within the first seeds", () => {
    const reached = new Set(
      seeds.slice(0, 32).flatMap((seed) => printJourney(seed, false).actions),
    );
    expect([...reached].sort()).toEqual([
      "cancel-button",
      "cancel-escape",
      "choose-b-plate-1",
      "choose-b-plate-2",
      "open",
      "refresh",
      "replace-a",
      "replace-b",
      "send-double-click",
      "send-double-enter",
      "send-same-tick",
      "withdraw-b",
    ]);
  });
});

describe("Exploration outcome", () => {
  type Step = { title: string; error?: unknown; steps?: Step[] };
  type Result = { status: string; errors: unknown[]; steps: Step[] };
  const failure = { message: "expected" };
  function report(result: Result | null, errors: unknown[] = []): ExplorationReport {
    const passed = result?.status === "passed";
    return {
      errors,
      stats: { expected: Number(passed), unexpected: Number(!passed) },
      suites: result
        ? [{ specs: [], suites: [{ specs: [{ tests: [{ results: [result] }] }] }] }]
        : [],
    };
  }
  function failedAt(check: string, probe?: { error?: unknown }) {
    return report({
      status: "failed",
      errors: [failure],
      steps: [
        { title: "open" },
        { title: "refresh", error: failure, steps: [{ title: check, error: failure }] },
        ...(probe ? [{ title: SERVICE_PROBE, ...probe }] : []),
      ],
    });
  }

  it.each(Object.entries(CHECKS))("names the defect behind %s", (check, defect) => {
    expect(classify(1, failedAt(check, {}))).toEqual({
      outcome: defect,
      path: ["open", "refresh"],
    });
  });
  it("blames the environment when a service stops answering", () => {
    expect(classify(1, failedAt("Check chosen revision", { error: failure })).outcome).toBe(
      "environment",
    );
  });
  it("blames the environment when no test could run", () => {
    expect(classify(1, report(null, [failure])).outcome).toBe("environment");
  });
  it("does not name a defect for a failure outside a product check", () => {
    expect(classify(1, failedAt("Upload fixture", {})).outcome).toBe("unclassified");
  });
  it("does not name a defect for an interrupted check", () => {
    const interrupted = report({
      status: "timedOut",
      errors: [failure],
      steps: [{ title: "Check chosen revision", error: failure }],
    });
    expect(classify(1, interrupted).outcome).toBe("unclassified");
  });
  it("passes only a completed run", () => {
    const passed = report({ status: "passed", errors: [], steps: [{ title: "open" }] });
    expect(classify(0, passed)).toEqual({ outcome: "passed", path: ["open"] });
    expect(classify(1, passed).outcome).toBe("unclassified");
  });
});
