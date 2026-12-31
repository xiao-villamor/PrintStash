/** What a run found must outlive a failure to end what it used, and that failure must be told. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { failuresAmong, thenClose } from "../e2e-real/explorer/closing";

const fail = (reason: string) => async () => {
  throw new Error(reason);
};

describe("failuresAmong", () => {
  it("does each task whatever becomes of the others", async () => {
    const done: string[] = [];
    const reasons = await failuresAmong([fail("a"), async () => void done.push("b"), fail("c")]);
    expect({ reasons, done }).toEqual({ reasons: ["a", "c"], done: ["b"] });
  });
});

describe("thenClose", () => {
  it("gives the result beside what could not be ended", async () => {
    expect(await thenClose(async () => 7, [fail("stuck")])).toEqual({
      result: 7,
      unclosed: ["stuck"],
    });
  });
  it("throws the error of the work when the rest ends well", async () => {
    const error = new Error("broken");
    const work = async () => {
      throw error;
    };
    await expect(thenClose(work, [async () => undefined])).rejects.toBe(error);
  });
  it("tells both errors", async () => {
    await expect(thenClose(fail("broken"), [fail("stuck")])).rejects.toThrow(/^broken\n.*stuck$/);
  });
});
