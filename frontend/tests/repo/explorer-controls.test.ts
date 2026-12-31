/**
 * A person who loses a right finds the button gone or disabled, and that is no failure. A button
 * that is there and does not answer is one, and must not pass for the first.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { Prevented, pressIfPossible } from "../e2e-real/explorer/controls";

type Control = { count: number; visible: boolean; disabled: boolean };
const THERE: Control = { count: 1, visible: true, disabled: false };

async function pressed(after: Partial<Control>, before = THERE) {
  let now = before;
  const timeouts: number[] = [];
  const error = await pressIfPossible(
    { setDefaultTimeout: (ms) => void timeouts.push(ms) },
    {
      control: {
        count: async () => now.count,
        isVisible: async () => now.visible,
        isDisabled: async () => now.disabled,
      },
      press: async () => {
        now = { ...before, ...after };
        throw new Error("Timeout 3000ms exceeded");
      },
    },
    15_000,
  ).catch((failure: Error) => failure);
  return { error, timeouts };
}

describe("a press that fails", () => {
  it.each<{ what: string; after: Partial<Control> }>([
    { what: "is gone", after: { count: 0 } },
    { what: "is hidden", after: { visible: false } },
    { what: "is disabled", after: { disabled: true } },
  ])("is prevented when the control $what", async ({ after }) => {
    expect((await pressed(after)).error).toBeInstanceOf(Prevented);
  });
  it.each<{ what: string; before: Control }>([
    { what: "is there", before: THERE },
    { what: "is a field for files, which is never seen", before: { ...THERE, visible: false } },
  ])("keeps its own error when the control $what", async ({ before }) => {
    const { error, timeouts } = await pressed({}, before);
    expect(error).not.toBeInstanceOf(Prevented);
    expect(error).toMatchObject({ message: "Timeout 3000ms exceeded" });
    expect(timeouts).toEqual([3_000, 15_000]);
  });
  it("cannot be prevented without a control", async () => {
    const press = async () => undefined;
    const pressing = pressIfPossible(
      { setDefaultTimeout: () => undefined },
      { control: null, press },
      1,
    );
    await expect(pressing).rejects.toThrow("Nothing on the page is pressed");
  });
});
