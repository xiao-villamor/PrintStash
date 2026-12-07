/** Ingest completion retires stale reads without touching a replacement session. */
import { afterEach, describe, expect, it, vi } from "vitest";

import { queryClient, queryKeys, refreshVaultAfterIngest } from "@/lib/query-client";

import { clearLogin, retirePrivateSessionScope } from "@/lib/auth-store";

describe("refreshVaultAfterIngest", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    queryClient.clear();
  });

  it.each([
    { name: "session", retire: clearLogin },
    { name: "permission", retire: retirePrivateSessionScope },
  ])(
    "preserves replacement-$name projections after delayed ingest cancellation",
    async ({ retire }) => {
      const cancellation = Promise.withResolvers<void>();
      const cancelQueries = queryClient.cancelQueries.bind(queryClient);
      vi.spyOn(queryClient, "cancelQueries").mockImplementation(async (...args) => {
        await cancelQueries(...args);
        await cancellation.promise;
      });
      const refresh = refreshVaultAfterIngest();
      retire();
      const outlinerKey = [...queryKeys.outliner, "collections"];
      const pages = { pages: [{ items: [] }], pageParams: [null] };
      queryClient.setQueryData(outlinerKey, pages);
      queryClient.setQueryData(queryKeys.models, []);
      cancellation.resolve();
      await refresh;
      expect(queryClient.getQueryData(outlinerKey)).toEqual(pages);
      expect(queryClient.getQueryState(queryKeys.models)?.isInvalidated).toBe(false);
    },
  );

  it("refreshes current-session projections after delayed ingest cancellation", async () => {
    const cancellation = Promise.withResolvers<void>();
    const cancelQueries = queryClient.cancelQueries.bind(queryClient);
    vi.spyOn(queryClient, "cancelQueries").mockImplementation(async (...args) => {
      await cancelQueries(...args);
      await cancellation.promise;
    });
    const outlinerKey = [...queryKeys.outliner, "collections"];
    queryClient.setQueryData(outlinerKey, { pages: [{ items: [] }], pageParams: [null] });
    queryClient.setQueryData(queryKeys.models, []);
    const refresh = refreshVaultAfterIngest();
    cancellation.resolve();
    await refresh;
    expect(queryClient.getQueryData(outlinerKey)).toBeUndefined();
    expect(queryClient.getQueryState(queryKeys.models)?.isInvalidated).toBe(true);
  });
});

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

describe("outliner mutation refresh", () => {
  it("discards pages when an ingest finishes", async () => {
    const key = [...queryKeys.outliner, "collections"];
    queryClient.setQueryData(key, { pages: [{ items: [] }], pageParams: [null] });
    await refreshVaultAfterIngest();
    expect(queryClient.getQueryData(key)).toBeUndefined();
    queryClient.clear();
  });
});
