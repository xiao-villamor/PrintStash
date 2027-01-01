/** A slicing preference belongs to one account in the current browser. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearLogin, storeLogin } from "@/lib/auth-store";
import { getSessionVersion } from "@/lib/session-transport";
import { readPreferredEngine, writePreferredEngine } from "../engine-preference";

const maker = { id: 71, username: "maker", email: null, is_superuser: false };
const other = { ...maker, username: "designer" };

beforeEach(() => {
  localStorage.clear();
  storeLogin("", maker);
});
afterEach(() => {
  vi.restoreAllMocks();
  clearLogin();
});

describe("preferred slicing engine", () => {
  it("remembers a choice only for this account", () => {
    expect(writePreferredEngine(getSessionVersion(), "desk")).toBe(true);
    storeLogin("", other);
    expect(readPreferredEngine()).toBeNull();
    expect(writePreferredEngine(getSessionVersion(), "browser")).toBe(true);
    storeLogin("", maker);
    expect(readPreferredEngine()).toBe("desk");
    expect(writePreferredEngine(getSessionVersion(), null)).toBe(true);
    expect(readPreferredEngine()).toBeNull();
    storeLogin("", other);
    expect(readPreferredEngine()).toBe("browser");
  });
  it("ignores a damaged local choice", () => {
    expect(writePreferredEngine(getSessionVersion(), "desk")).toBe(true);
    const key = Object.keys(localStorage).find((key) => localStorage.getItem(key) === "desk");
    if (!key) throw new Error("Missing browser choice");
    for (const value of ["../desk", "", "a".repeat(97), "foo?bar"]) {
      localStorage.setItem(key, value);
      expect(readPreferredEngine()).toBeNull();
    }
    clearLogin();
    expect(readPreferredEngine()).toBeNull();
  });
  it("refuses to write after the account changes", () => {
    const previous = getSessionVersion();
    storeLogin("", { ...maker, id: 72 });
    expect(writePreferredEngine(previous, "browser")).toBe(false);
    expect(readPreferredEngine()).toBeNull();
  });
  it("keeps slicing usable without local storage", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("not available");
    });
    expect(writePreferredEngine(getSessionVersion(), "browser")).toBe(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("not available");
    });
    expect(readPreferredEngine()).toBeNull();
    expect(writePreferredEngine(getSessionVersion(), "browser")).toBe(false);
  });
});
