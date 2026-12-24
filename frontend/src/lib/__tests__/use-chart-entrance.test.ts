/** An entrance belongs to the first drawing: it leaves with its animation and never comes back. */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useChartEntrance } from "@/lib/use-chart-entrance";

describe("useChartEntrance", () => {
  it("plays when the mark is first drawn", () => {
    const { result } = renderHook(() => useChartEntrance("chart-draw"));
    expect(result.current.className).toBe("chart-draw");
  });

  it("stays finished through later readings", () => {
    const { result, rerender } = renderHook(() => useChartEntrance("chart-draw"));
    act(() => result.current.onAnimationEnd());
    rerender();
    expect(result.current.className).toBe("");
  });
});
