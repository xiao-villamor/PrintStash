/** The mutation command breaks only the named modules, and reports what a reader can act on. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { select, SelectionError, summary, type MutationReport } from "../../scripts/mutate";

const MODULE = "src/lib/stats-range.ts";
const TEST = "src/lib/__tests__/stats-range.test.ts";

describe("the mutation command's selection", () => {
  it.each([
    { typed: "directly", args: [MODULE, "--", TEST] },
    { typed: "through pnpm", args: ["--", `./${MODULE}`, "--", TEST] },
  ])("reads modules and tests typed $typed", ({ args }) => {
    expect(select(args)).toEqual({ modules: [MODULE], tests: [TEST] });
  });

  it.each([
    { refused: "nothing", args: [], reason: "Usage" },
    { refused: "a module without tests", args: [MODULE], reason: "Usage" },
    { refused: "a missing file", args: ["src/no.ts", "--", TEST], reason: "not a file" },
    { refused: "a file outside", args: ["../README.md", "--", TEST], reason: "not a file" },
    { refused: "a test as the module", args: [TEST, "--", TEST], reason: "not production code" },
    {
      refused: "a script as the module",
      args: ["scripts/mutate.ts", "--", TEST],
      reason: "not production code",
    },
    { refused: "a module as the test", args: [MODULE, "--", MODULE], reason: "not a test" },
  ])("refuses $refused", ({ args, reason }) => {
    expect(() => select(args)).toThrow(SelectionError);
    expect(() => select(args)).toThrow(reason);
  });
});

describe("the mutation command's report", () => {
  it("shows each accepted edit with the code it replaced", () => {
    const at = (line: number, start: number, end: number) => ({
      start: { line, column: start },
      end: { line, column: end },
    });
    const report: MutationReport = {
      files: {
        "src/lib/a.ts": {
          source: "const a = 1;\nif (a > 1) stop();\n",
          mutants: [
            { status: "Survived", replacement: "a >= 1", location: at(2, 5, 10) },
            { status: "Killed", replacement: "true", location: at(2, 5, 10) },
            { status: "NoCoverage", replacement: "2", location: at(1, 11, 12) },
          ],
        },
      },
    };

    expect(summary(report).split("\n")).toEqual([
      "src/lib/a.ts:2  a > 1  ->  a >= 1",
      "3 edits: 1 accepted by the tests, 1 on lines they never run",
    ]);
  });
});
