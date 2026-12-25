/**
 * Query keys nest under their resource, which is what invalidation matches on.
 * The shared client repeats reads lost with the connection for the session that
 * asked for them and for nobody else.
 */
import { QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin, storeLogin } from "@/lib/auth-store";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { queryClient, queryKeys } from "@/lib/query-client";

describe("queryKeys", () => {
  it("derives detail keys as a prefix of the resource key for partial matching", () => {
    expect(queryKeys.model(7)).toEqual(["models", 7]);
    expect(queryKeys.model(7)[0]).toBe(queryKeys.models[0]);
    expect(queryKeys.printer(3)).toEqual(["printers", 3]);
    expect(queryKeys.printer(3)[0]).toBe(queryKeys.printers[0]);
  });

  it("maps filament/printer profile keys to their backend resource roots", () => {
    expect(queryKeys.filamentProfiles).toEqual(["filament-profiles"]);
    expect(queryKeys.printerProfiles).toEqual(["printer-profiles"]);
  });
});

describe("the shared client after a lost connection", () => {
  const read = vi.fn<() => Promise<string>>();
  const opened = vi.fn<() => Promise<EventSocket>>();
  let stop: () => void;

  beforeEach(async () => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0);
    storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
    opened.mockReset().mockRejectedValue(new TypeError("Failed to fetch"));
    setEventSocketFactory(opened);
    read.mockReset().mockRejectedValue(new TypeError("Failed to fetch"));
    stop = new QueryObserver(queryClient, {
      queryKey: ["read"],
      queryFn: read,
      retry: false,
    }).subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
  });

  afterEach(() => {
    stop();
    clearLogin();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("waits for the server to return", async () => {
    await vi.advanceTimersByTimeAsync(60_000);

    expect(opened.mock.calls.length).toBeGreaterThan(1);
  });

  it("stops waiting after sign-out", async () => {
    clearLogin();
    opened.mockClear();

    await vi.advanceTimersByTimeAsync(60_000);

    expect(opened).not.toHaveBeenCalled();
    expect(read).toHaveBeenCalledOnce();
  });
});
