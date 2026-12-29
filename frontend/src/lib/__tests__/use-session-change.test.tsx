/**
 * What a view holds for one account must not be shown to the next one. The
 * subscription has to survive renders, run the newest callback and end with
 * the view.
 */
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { clearLogin } from "@/lib/auth-store";
import { useSessionChange } from "@/lib/use-session-change";

describe("useSessionChange", () => {
  it("runs the callback of the last render when the account changes", () => {
    const first = vi.fn<() => void>();
    const last = vi.fn<() => void>();
    const { rerender } = renderHook(({ forget }) => useSessionChange(forget), {
      initialProps: { forget: first },
    });
    rerender({ forget: last });

    act(() => clearLogin());

    expect(first).not.toHaveBeenCalled();
    expect(last).toHaveBeenCalledOnce();
  });

  it("stops when the view closes", () => {
    const forget = vi.fn<() => void>();
    const { unmount } = renderHook(() => useSessionChange(forget));

    unmount();
    clearLogin();

    expect(forget).not.toHaveBeenCalled();
  });
});
