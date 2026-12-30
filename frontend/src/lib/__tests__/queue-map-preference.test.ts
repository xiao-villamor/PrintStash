/** The queue remembers whether the user chose the map or the table, and works without storage. */
import { afterEach, describe, expect, it, vi } from "vitest";

import { readQueueOverview, rememberQueueOverview } from "@/lib/queue-map-preference";

const KEY = "printstash.queue.view";

describe("queue view preference", () => {
  afterEach(() => vi.restoreAllMocks());

  it.each(["map", "table"] as const)("remembers the %s", (view) => {
    rememberQueueOverview(view);
    expect(readQueueOverview()).toBe(view);
  });

  it.each([null, "", "list"])("treats %j in storage as not chosen", (stored) => {
    localStorage.clear();
    if (stored !== null) localStorage.setItem(KEY, stored);
    expect(readQueueOverview()).toBeNull();
  });

  it("goes on when the browser blocks storage", () => {
    const blocked = () => {
      throw new DOMException("Blocked", "SecurityError");
    };
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(blocked);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(blocked);

    expect(() => rememberQueueOverview("table")).not.toThrow();
    expect(readQueueOverview()).toBeNull();
  });
});
