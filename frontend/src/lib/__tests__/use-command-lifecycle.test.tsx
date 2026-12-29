/**
 * A settings command can outlive the view that sent it, the account that
 * authorized it, or the permission it needed. These tests pin who may still
 * publish its answer, through the hook every one of those commands uses.
 */
import { StrictMode } from "react";
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { clearLogin, storeLogin } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";

const OTHER = { id: 2, username: "other", email: null, is_superuser: false };

describe("useCommandLifecycle", () => {
  it("takes one command at a time", () => {
    const { result } = renderHook(() => useCommandLifecycle());
    const command = result.current.begin();

    expect(result.current.isBusy()).toBe(true);
    expect(() => result.current.begin()).toThrow("already pending");

    expect(result.current.end(command)).toBe(true);
    expect(result.current.isBusy()).toBe(false);
  });

  it("retires the command of the account that left", () => {
    const forget = vi.fn<() => void>();
    const { result } = renderHook(() => useCommandLifecycle({ onSessionChange: forget }));
    const session = getSessionVersion();
    const command = result.current.begin();
    expect(result.current.isCurrent(session)).toBe(true);

    act(() => storeLogin("", OTHER));

    expect(command.signal.aborted).toBe(true);
    expect(forget).toHaveBeenCalledOnce();
    expect(result.current.isLive()).toBe(true);
    expect(result.current.isCurrent(session)).toBe(false);
    expect(result.current.isCurrent(getSessionVersion())).toBe(true);
  });

  it("does not let a retired command free the place of the one after it", () => {
    const { result } = renderHook(() => useCommandLifecycle());
    const retired = result.current.begin();
    act(() => clearLogin());
    const next = result.current.begin();

    expect(result.current.end(retired)).toBe(false);
    expect(result.current.owns(next)).toBe(true);
    expect(next.signal.aborted).toBe(false);
  });

  it("aborts the command when the view closes", () => {
    const forget = vi.fn<() => void>();
    const { result, unmount } = renderHook(() => useCommandLifecycle({ onSessionChange: forget }));
    const lifecycle = result.current;
    const command = lifecycle.begin();

    unmount();
    clearLogin();

    expect(command.signal.aborted).toBe(true);
    expect(lifecycle.isLive()).toBe(false);
    expect(lifecycle.isCurrent(getSessionVersion())).toBe(false);
    expect(forget).not.toHaveBeenCalled();
  });

  it("aborts the command when the permission it needed is withdrawn", () => {
    const { result, rerender } = renderHook(({ allowed }) => useCommandLifecycle({ allowed }), {
      initialProps: { allowed: true },
    });
    const command = result.current.begin();

    rerender({ allowed: false });

    expect(command.signal.aborted).toBe(true);
    expect(result.current.isBusy()).toBe(false);
    expect(result.current.isLive()).toBe(true);
  });

  it("keeps the command across renders", () => {
    const { result, rerender } = renderHook(() =>
      useCommandLifecycle({ onSessionChange: () => {} }),
    );
    const lifecycle = result.current;
    const command = lifecycle.begin();

    rerender();

    expect(result.current).toBe(lifecycle);
    expect(command.signal.aborted).toBe(false);
  });

  it("is live after React mounts it twice in development", () => {
    const { result } = renderHook(() => useCommandLifecycle(), { wrapper: StrictMode });

    expect(result.current.isLive()).toBe(true);
  });
});
