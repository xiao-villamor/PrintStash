/** A range change travels from the layout on screen; only a resize or reduced motion jumps. */
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PlotTarget } from "@/components/statistics/plot-frame";
import { useFrame } from "@/components/statistics/use-plot-frame";

function target(top: number): PlotTarget {
  return {
    points: [{ at: 1, values: { value: top } }],
    start: 0,
    end: 2,
    top,
    valueTicks: [],
    bucketTicks: [],
    gutter: 40,
    span: 1,
    level: null,
    columns: true,
  };
}

function show() {
  return renderHook(({ top, width }) => useFrame(target(top), width), {
    initialProps: { top: 10, width: 600 },
  });
}

const drawn = (hook: ReturnType<typeof show>) => hook.result.current.points[0]?.values.value ?? 0;
const wait = (ms: number) => {
  act(() => vi.advanceTimersByTime(ms));
};

describe("useFrame", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: false, media: query }));
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("passes between the two readings", () => {
    const hook = show();
    hook.rerender({ top: 20, width: 600 });
    wait(170);
    expect(drawn(hook)).toBeGreaterThan(10);
    expect(drawn(hook)).toBeLessThan(20);
  });

  it("lands on the new reading", () => {
    const hook = show();
    hook.rerender({ top: 20, width: 600 });
    wait(400);
    expect(drawn(hook)).toBe(20);
  });

  it("carries on from the layout on screen when the range changes again", () => {
    const hook = show();
    hook.rerender({ top: 20, width: 600 });
    wait(170);
    const interrupted = drawn(hook);
    hook.rerender({ top: 40, width: 600 });
    wait(20);
    expect(drawn(hook)).toBeCloseTo(interrupted, 0);
  });

  it("fits a resized plot at once", () => {
    const hook = show();
    hook.rerender({ top: 20, width: 900 });
    expect(drawn(hook)).toBe(20);
  });

  it("jumps to the new reading under reduced motion", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: true, media: query }));
    const hook = show();
    hook.rerender({ top: 20, width: 600 });
    expect(drawn(hook)).toBe(20);
  });
});
