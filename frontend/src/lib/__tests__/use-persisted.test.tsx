/** A preference that is lost, or that breaks the page when storage is refused, is noticed late. */
import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { usePersisted } from "@/lib/use-persisted";

describe("usePersisted", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });
  afterEach(() => vi.restoreAllMocks());

  it("follows the value until it is null", () => {
    const write = ({ text }: { text: string | null }) => usePersisted("local", "width", text);
    const { rerender } = renderHook<void, Parameters<typeof write>[0]>(write, {
      initialProps: { text: "300" },
    });
    expect(localStorage.getItem("width")).toBe("300");

    rerender({ text: "420" });
    expect(localStorage.getItem("width")).toBe("420");

    rerender({ text: null });
    expect(localStorage.getItem("width")).toBeNull();
  });

  it("leaves what is stored alone when it has nothing to say", () => {
    localStorage.setItem("width", "300");

    renderHook(() => usePersisted("local", "width", undefined));

    expect(localStorage.getItem("width")).toBe("300");
  });

  it("keeps session values out of the shared storage", () => {
    renderHook(() => usePersisted("session", "open", "[]"));

    expect(sessionStorage.getItem("open")).toBe("[]");
    expect(localStorage.getItem("open")).toBeNull();
  });

  it("keeps the page working when the browser refuses storage", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });

    expect(() => renderHook(() => usePersisted("local", "width", "300"))).not.toThrow();
  });
});
