/** The transport keeps window identity, query cancellation and private scope intact. */
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { energyConnectionsOptions, energyMeterOptions } from "../queries";
import { ApiError } from "@/lib/errors";

describe("energy query transport", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("uses the returned cursor for the next private page", async () => {
    const fetch = vi
      .fn<typeof globalThis.fetch>()
      .mockImplementation(async () => new Response(JSON.stringify({ items: [], next_cursor: 51 })));
    vi.stubGlobal("fetch", fetch);
    const client = new QueryClient();
    const options = energyConnectionsOptions("scope");
    const first = await client.fetchInfiniteQuery(options);
    expect(first.pages[0]?.next_cursor).toBe(51);
    await client.fetchInfiniteQuery({ ...options, pages: 2 });
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      "/api/v1/energy/connections?limit=50",
      "/api/v1/energy/connections?limit=50",
      "/api/v1/energy/connections?cursor=51&limit=50",
    ]);
  });

  it("forwards query cancellation to the meter HTTP request", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(
      (_url, init) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => reject(init.signal?.reason), {
            once: true,
          });
        }),
    );
    vi.stubGlobal("fetch", fetch);
    const client = new QueryClient();
    const options = energyMeterOptions("scope", 3, 24);
    const fetchResult = client.fetchQuery(options).catch((error: Error) => error);
    expect(fetch).toHaveBeenCalledOnce();
    await client.cancelQueries({ queryKey: options.queryKey });
    await fetchResult;
    expect(fetch.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
    expect(client.getQueryData(options.queryKey)).toBeUndefined();
  });

  it("discards raw server diagnostics from query errors", async () => {
    vi.stubGlobal(
      "fetch",
      async () => new Response('{"detail":"http://synthetic.invalid/secret"}', { status: 403 }),
    );
    const client = new QueryClient();
    const options = energyConnectionsOptions("scope");
    await expect(client.fetchInfiniteQuery(options)).rejects.toEqual(new ApiError(403, "403", ""));
  });
});
