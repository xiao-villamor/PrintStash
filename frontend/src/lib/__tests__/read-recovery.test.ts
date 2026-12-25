/*
 * A read lost with the connection repeats by itself when the server returns.
 *
 * Without this a screen that was loading during a five second drop keeps its
 * error until the reader reloads. Only a lost connection qualifies: repeating a
 * read the server refused would hide a real failure behind endless requests, so
 * a refusal is never repeated and a lost read is repeated a bounded number of
 * times. Writes are never repeated, because nobody knows whether they arrived.
 */
import { InfiniteQueryObserver, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { clearLogin, storeLogin } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { createReadRecovery, RECOVERY_LIMIT, type ReadRecovery } from "@/lib/read-recovery";

const offline = () => new TypeError("Failed to fetch");
const opened = vi.fn<() => Promise<EventSocket>>();

let sockets: EventSocket[];
let recovery: ReadRecovery;
let client: QueryClient;
let stops: (() => void)[];

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0);
  storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
  sockets = [];
  stops = [];
  opened.mockReset();
  opened.mockImplementation(async () => {
    const socket: EventSocket = {
      onopen: null,
      onclose: null,
      onmessage: null,
      send: () => {},
      close: () => {},
    };
    sockets.push(socket);
    return socket;
  });
  setEventSocketFactory(opened);
  recovery = createReadRecovery();
  client = new QueryClient({
    queryCache: recovery.cache,
    defaultOptions: { queries: { retry: false } },
  });
});

afterEach(() => {
  for (const stop of stops) stop();
  recovery.forget();
  client.clear();
  clearLogin();
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function show(read: () => Promise<string>, options: { enabled?: boolean } = {}): () => void {
  const observer = new QueryObserver(client, { queryKey: ["read"], queryFn: read, ...options });
  const stop = observer.subscribe(() => {});
  stops.push(stop);
  return stop;
}

async function serverReturns(): Promise<void> {
  await vi.advanceTimersByTimeAsync(10_000);
  const socket = sockets.at(-1)!;
  socket.onopen?.();
  socket.onmessage?.({ data: JSON.stringify({ type: "resync" }) });
  await vi.advanceTimersByTimeAsync(0);
}

describe("reads lost with the connection", () => {
  it.each([
    { failure: "a refused connection", error: offline() },
    { failure: "a proxy's 502", error: new ApiError(502, "502", "502") },
    { failure: "a proxy's 503", error: new ApiError(503, "503", "503") },
    { failure: "a proxy's 504", error: new ApiError(504, "504", "504") },
  ])("repeats a read after $failure once the server returns", async ({ error }) => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(error);
    read.mockResolvedValue("shown");
    show(read);
    await vi.advanceTimersByTimeAsync(0);
    expect(client.getQueryState(["read"])?.status).toBe("error");

    await serverReturns();

    expect(client.getQueryData(["read"])).toBe("shown");
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("waits for the server instead of polling it with reads", async () => {
    opened.mockRejectedValue(offline());
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    show(read);

    await vi.advanceTimersByTimeAsync(120_000);

    expect(read).toHaveBeenCalledOnce();
  });

  it.each([
    { failure: "a server error", error: new ApiError(500, "internal", "Failed") },
    { failure: "a missing record", error: new ApiError(404, "not_found", "Missing") },
    { failure: "a PrintStash 503", error: new ApiError(503, "storage_offline", "Offline") },
    { failure: "a bug in the page", error: new TypeError("x is undefined") },
  ])("never repeats a read after $failure", async ({ error }) => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(error);
    show(read);
    await vi.advanceTimersByTimeAsync(120_000);

    expect(read).toHaveBeenCalledOnce();
    expect(opened).not.toHaveBeenCalled();
  });

  it("stops after a bounded number of repeats", async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    show(read);
    await vi.advanceTimersByTimeAsync(0);

    for (let returns = 0; returns < RECOVERY_LIMIT + 3; returns += 1) await serverReturns();

    expect(read).toHaveBeenCalledTimes(1 + RECOVERY_LIMIT);
  });

  it("allows the full number of repeats again after a success", async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    show(read);
    await vi.advanceTimersByTimeAsync(0);
    for (let returns = 1; returns < RECOVERY_LIMIT; returns += 1) await serverReturns();
    read.mockResolvedValueOnce("shown");
    await serverReturns();
    expect(client.getQueryData(["read"])).toBe("shown");
    read.mockClear();

    void client.refetchQueries({ queryKey: ["read"] }).catch(() => {});
    await vi.advanceTimersByTimeAsync(0);
    for (let returns = 0; returns < RECOVERY_LIMIT + 3; returns += 1) await serverReturns();

    expect(read).toHaveBeenCalledTimes(1 + RECOVERY_LIMIT);
  });

  it("leaves a read whose screen has closed alone", async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    const close = show(read);
    await vi.advanceTimersByTimeAsync(0);

    close();
    await serverReturns();

    expect(read).toHaveBeenCalledOnce();
  });

  it("repeats a failed next page as a next page", async () => {
    const read = vi
      .fn<(context: { pageParam: number }) => Promise<string>>()
      .mockResolvedValueOnce("page 0")
      .mockRejectedValueOnce(offline())
      .mockResolvedValueOnce("page 1");
    const observer = new InfiniteQueryObserver(client, {
      queryKey: ["pages"],
      queryFn: read,
      initialPageParam: 0,
      getNextPageParam: (_last: string, pages: string[]) => pages.length,
    });
    stops.push(observer.subscribe(() => {}));
    await vi.advanceTimersByTimeAsync(0);
    void observer.fetchNextPage();
    await vi.advanceTimersByTimeAsync(0);

    await serverReturns();

    expect(observer.getCurrentResult().data?.pages).toEqual(["page 0", "page 1"]);
    expect(read.mock.calls.map(([context]) => context.pageParam)).toEqual([0, 1, 1]);
  });

  it("forgets lost reads on request", async () => {
    const read = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    show(read);
    await vi.advanceTimersByTimeAsync(0);

    recovery.forget();
    await vi.advanceTimersByTimeAsync(120_000);

    expect(read).toHaveBeenCalledOnce();
    expect(opened).toHaveBeenCalledOnce();
  });
});

describe("work outside lost reads", () => {
  it("opens no connection for a read that succeeds", async () => {
    show(async () => "shown");
    await vi.advanceTimersByTimeAsync(120_000);

    expect(opened).not.toHaveBeenCalled();
  });

  it("never repeats a write", async () => {
    const write = vi.fn<() => Promise<string>>().mockRejectedValue(offline());
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(offline());
    read.mockResolvedValue("shown");
    show(read);
    const mutation = client.getMutationCache().build(client, { mutationFn: write });
    await expect(mutation.execute(undefined)).rejects.toThrow("Failed to fetch");

    await serverReturns();

    expect(read).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenCalledOnce();
  });
});
