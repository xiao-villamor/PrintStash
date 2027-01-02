/*
 * The query hooks, and the two properties that decide whether the vault feels
 * broken.
 *
 * **Freshness.** Collections, tags, printers, profiles and vault stats all pass
 * Query-owned freshness, because every one of them changes as a *result* of something the
 * user just did. A cached collection list after creating a collection shows the
 * user their new folder missing.
 *
 * **Continuity.** When a filter changes, the outliner and the facet groups must
 * stay mounted while the new data loads. Unmounting them is what produces the
 * layout collapsing and snapping back on every keystroke in a filter box — the
 * data is right either way, so nothing but a test like this notices.
 *
 * The `enabled` gate is asserted in both directions. A hook that fetches while
 * disabled is a request against a route the user may have no role on, which
 * surfaces as a spurious 403 in the console on pages that look fine.
 *
 * **Warm navigation.** Opening a folder must not drop the grid back to its
 * first-load skeleton, and a folder warmed on hover must be read from the cache
 * entry the prefetch filled — a warmer that fills a different key is a request
 * the user pays for twice.
 *
 * Pagination is server-owned: the sort goes to the server and the next cursor is
 * requested only on demand. A client that re-sorted locally would paginate a
 * different order than the one it displays.
 */
import { NO_PREVIEWS } from "@/types/previews";
import { anEditingBase, aSpool, aSpoolmanStatus } from "@/test-support/factories";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { queryKeys } from "@/lib/query-client";

import {
  QueryApiProvider,
  currentPickerStock,
  defaultQueryApi,
  useCollectionChildren,
  useCollectionLookup,
  useCollectionLookupById,
  useCollectionReadme,
  useCollectionSearch,
  useFilamentProfiles,
  useLibraryPrefetch,
  useModelFacets,
  useModelList,
  useMultipartModels,
  usePrinterProfiles,
  usePrinters,
  useOutlinerModels,
  useTags,
  useVaultStats,
  useVaultConfig,
  type QueryApi,
} from "@/lib/queries";
import type {
  FilamentProfileRead,
  ModelFacetsRead,
  ModelListItem,
  ModelPageRead,
  MultipartModelListItem,
  OutlinerModelRead,
  PrinterProfileRead,
  TagRead,
  VaultStatsRead,
} from "@/types";
import { aOutlinerModel, aCollectionNode, aPrinter, aVaultConfig } from "@/test-support/factories";

describe("currentPickerStock", () => {
  const updatedAt = Date.parse("2026-10-04T10:00:00Z");
  const rows = [aSpool()];

  it("distinguishes confirmed empty stock from unavailable stock", () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus());
    expect(currentPickerStock(client)).toBeUndefined();
    client.setQueryData(queryKeys.spools, []);
    expect(currentPickerStock(client)).toEqual([]);
  });

  it("rejects local selections from before a restore", () => {
    const client = new QueryClient();
    const settings = aSpoolmanStatus({ enabled: false, local_inventory: true, base_url: null });
    const local = [
      aSpool({ filament_id: null, selection_target: `local-target-e${settings.edit_epoch}` }),
    ];
    client.setQueryData(queryKeys.spoolmanStatus, settings);
    client.setQueryData(queryKeys.spools, local);
    expect(currentPickerStock(client)).toEqual(local);
    client.setQueryData(queryKeys.spoolmanStatus, { ...settings, edit_epoch: "b".repeat(32) });
    expect(currentPickerStock(client)).toBeUndefined();
  });

  it("expires stock at the deadline without an observer", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(updatedAt + 5 * 60_000 - 1);
      const client = new QueryClient();
      client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus());
      client.setQueryData(queryKeys.spools, rows, { updatedAt });
      expect(currentPickerStock(client)).toEqual(rows);

      vi.setSystemTime(updatedAt + 5 * 60_000);
      expect(currentPickerStock(client)).toBeUndefined();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([401, 403, 412])("withholds warm rows after settings HTTP %i", async (status) => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus());
    client.setQueryData(queryKeys.spools, rows);
    await expect(
      client.fetchQuery({
        queryKey: queryKeys.spoolmanStatus,
        queryFn: () => Promise.reject(new Error(`HTTP ${status}: refused`)),
      }),
    ).rejects.toThrow("refused");
    expect(currentPickerStock(client)).toBeUndefined();
  });

  it("withholds stock after its own list revalidation fails", async () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus());
    client.setQueryData(queryKeys.spools, rows);
    await expect(
      client.fetchQuery({
        queryKey: queryKeys.spools,
        queryFn: () => Promise.reject(new Error("HTTP 503: unavailable")),
      }),
    ).rejects.toThrow("unavailable");
    expect(currentPickerStock(client)).toBeUndefined();
  });

  it("withholds stock marked unavailable by a status read", () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus());
    client.setQueryData(queryKeys.spools, { kind: "unavailable", error: new Error("unavailable") });
    expect(currentPickerStock(client)).toBeUndefined();
  });

  it("withholds stock when settings disable the connection", () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.spoolmanStatus, aSpoolmanStatus({ enabled: false }));
    client.setQueryData(queryKeys.spools, rows);
    expect(currentPickerStock(client)).toBeUndefined();
  });
});

// The hooks are thin, but they encode two real contracts worth locking down:
// (1) shared reads preserve their endpoint parameters and Query ownership, and
// (2) usePrinters honours `enabled` so non-admins don't fetch a list they
// can't use.
//
// The hooks take their api through `QueryApiProvider`, so these stubs stand in
// for exactly the reads the hooks below perform; every other member keeps its
// real implementation and is never reached from here.
const stubs = {
  getCollectionReadme: vi.fn<QueryApi["getCollectionReadme"]>(),
  listCollectionChildren: vi.fn<QueryApi["listCollectionChildren"]>(),
  lookupCollection: vi.fn<QueryApi["lookupCollection"]>(),
  lookupCollectionById: vi.fn<QueryApi["lookupCollectionById"]>(),
  searchCollections: vi.fn<QueryApi["searchCollections"]>(),
  getModelFacets: vi.fn<QueryApi["getModelFacets"]>(),
  getVaultConfig: vi.fn<QueryApi["getVaultConfig"]>(),
  getVaultStats: vi.fn<QueryApi["getVaultStats"]>(),
  listFilamentProfiles: vi.fn<QueryApi["listFilamentProfiles"]>(),
  listModelPage: vi.fn<QueryApi["listModelPage"]>(),
  listMultipartModels: vi.fn<QueryApi["listMultipartModels"]>(),
  listOutlinerModels: vi.fn<QueryApi["listOutlinerModels"]>(),
  listPrinterProfiles: vi.fn<QueryApi["listPrinterProfiles"]>(),
  listPrinters: vi.fn<QueryApi["listPrinters"]>(),
  listTags: vi.fn<QueryApi["listTags"]>(),
};

const api: QueryApi = { ...defaultQueryApi, ...stubs };

const TIMESTAMP = "2026-01-01T00:00:00Z";

const tag: TagRead = { id: 1, name: "petg", slug: "petg", model_count: 1 };

const printer = aPrinter({ name: "Voron", moonraker_url: "http://10.0.0.1:7125" });

const printerProfile: PrinterProfileRead = {
  ...anEditingBase(),
  id: 1,
  name: "Ender",
  printer_model: null,
  slicer_name: null,
  nozzle_diameter_mm: null,
  expenses: null,
  notes: null,
  usage_count: 0,
  created_at: TIMESTAMP,
  updated_at: TIMESTAMP,
};

const filamentProfile: FilamentProfileRead = {
  ...anEditingBase(),
  id: 1,
  name: "PLA",
  material_type: null,
  material_brand: null,
  cost_per_kg: null,
  notes: null,
  usage_count: 0,
  spoolman_filament_id: null,
  density_g_cm3: null,
  diameter_mm: null,
  created_at: TIMESTAMP,
  updated_at: TIMESTAMP,
};

const vaultStats: VaultStatsRead = {
  model_count: 3,
  file_count: 0,
  source_file_count: 0,
  gcode_file_count: 0,
  collection_count: 0,
  tag_count: 0,
  printer_count: 0,
  indexed_size_bytes: 0,
  storage: {
    backend: "local",
    prefix: null,
    bucket: null,
    object_count: 0,
    total_size_bytes: 0,
    ok: true,
    error: null,
  },
};

const emptyPage: ModelPageRead = { items: [], next_cursor: null, total: 0 };

function makeListItem(id: number, name: string): ModelListItem {
  return {
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    id,
    name,
    slug: name.toLowerCase().replaceAll(" ", "-"),
    collection: null,
    collection_id: null,
    collection_label: null,
    source_url: null,
    effective_role: null,
    tags: [],
    thumbnail_url: null,
    previews: NO_PREVIEWS,
    file_count: 1,
    gcode_file_count: 0,
    mesh_file_id: null,
    bounding_box: null,
    printer_presence: [],
    updated_at: TIMESTAMP,
    print_summary: null,
    starred: false,
  };
}

function emptyFacets(): ModelFacetsRead {
  return {
    file_type: [],
    material_type: [],
    slicer_name: [],
    printer_model: [],
    revision_status: [],
    print_outcome: [],
    storage: [],
    printed: [],
  };
}

/** `staleTime` mirrors production's 30s when a test depends on freshness. */
function wrapper(options: { staleTime?: number; client?: QueryClient } = {}) {
  const client =
    options.client ??
    new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: options.staleTime ?? 0 } },
    });
  return ({ children }: { children: ReactNode }) => (
    <QueryApiProvider value={api}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </QueryApiProvider>
  );
}

beforeEach(() => {
  stubs.listCollectionChildren.mockResolvedValue({ items: [aCollectionNode()], next_cursor: null });
  stubs.lookupCollection.mockResolvedValue({ collection: aCollectionNode(), ancestors: [] });
  stubs.lookupCollectionById.mockResolvedValue({ collection: aCollectionNode(), ancestors: [] });
  stubs.searchCollections.mockResolvedValue({ items: [aCollectionNode()], next_cursor: null });
  stubs.listTags.mockResolvedValue([tag]);
  stubs.listPrinters.mockResolvedValue([printer]);
  stubs.listPrinterProfiles.mockResolvedValue([printerProfile]);
  stubs.listFilamentProfiles.mockResolvedValue([filamentProfile]);
  stubs.getVaultStats.mockResolvedValue(vaultStats);
  stubs.getVaultConfig.mockResolvedValue(aVaultConfig());
  stubs.listModelPage.mockResolvedValue(emptyPage);
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("taxonomy hooks", () => {
  it("loads the next child page only when requested", async () => {
    const first = aCollectionNode();
    const second = aCollectionNode({ id: 2, name: "Tools", path: "tools" });
    stubs.listCollectionChildren
      .mockResolvedValueOnce({ items: [first], next_cursor: "next" })
      .mockResolvedValueOnce({ items: [second], next_cursor: null });
    const { result } = renderHook(() => useCollectionChildren(null), { wrapper: wrapper() });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.listCollectionChildren).toHaveBeenCalledTimes(1);
    expect(stubs.listCollectionChildren).toHaveBeenCalledWith(null, null, undefined, {
      signal: expect.any(AbortSignal),
    });
    expect(result.current.data?.pages[0].items).toEqual([first]);
    await act(async () => {
      await result.current.fetchNextPage();
    });
    expect(stubs.listCollectionChildren).toHaveBeenNthCalledWith(2, null, "next", undefined, {
      signal: expect.any(AbortSignal),
    });
    await waitFor(() => expect(result.current.data?.pages[1]?.items).toEqual([second]));
  });

  it("leaves a closed child level idle", async () => {
    const { result } = renderHook(() => useCollectionChildren(3, { enabled: false }), {
      wrapper: wrapper(),
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.listCollectionChildren).not.toHaveBeenCalled();
  });

  it("leaves collection lookup idle without a path", async () => {
    const { result } = renderHook(() => useCollectionLookup(null), { wrapper: wrapper() });
    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.lookupCollection).not.toHaveBeenCalled();
  });

  it("refetches an authorized empty child level after invalidation", async () => {
    stubs.lookupCollection.mockResolvedValue({
      collection: aCollectionNode({ id: 41, child_count: 0 }),
      ancestors: [],
    });
    const { result } = renderHook(
      () => {
        const client = useQueryClient();
        const lookup = useCollectionLookup("parts");
        const children = useCollectionChildren(lookup.data?.collection.id ?? null, {
          enabled: lookup.data !== undefined,
        });
        return { children, client };
      },
      { wrapper: wrapper({ staleTime: 30_000 }) },
    );
    await waitFor(() => expect(result.current.children.isSuccess).toBe(true));
    expect(result.current.children.data?.pages).toEqual([{ items: [], next_cursor: null }]);
    expect(stubs.listCollectionChildren).not.toHaveBeenCalled();
    await act(async () => {
      await result.current.client.invalidateQueries({ queryKey: queryKeys.collectionChildren(41) });
    });
    expect(stubs.listCollectionChildren).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(result.current.children.data?.pages[0].items).toEqual([aCollectionNode()]),
    );
  });

  it("preserves already downloaded child pages when looking up a leaf", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 30_000 } },
    });
    const pages = {
      pages: [{ items: [aCollectionNode({ id: 42 })], next_cursor: "cursor" }],
      pageParams: [null],
    };
    client.setQueryData(queryKeys.collectionChildren(41), pages);
    stubs.lookupCollection.mockResolvedValue({
      collection: aCollectionNode({ id: 41, child_count: 0 }),
      ancestors: [],
    });
    const { result } = renderHook(() => useCollectionLookup("parts"), {
      wrapper: wrapper({ client }),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(client.getQueryData(queryKeys.collectionChildren(41))).toEqual(pages);
  });

  it("does not seed a leaf response that completes after cancellation", async () => {
    let finish!: (lookup: Awaited<ReturnType<QueryApi["lookupCollection"]>>) => void;
    stubs.lookupCollection.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useCollectionLookup("parts"), { wrapper: wrapper({ client }) });
    await waitFor(() => expect(stubs.lookupCollection).toHaveBeenCalled());
    await act(async () => {
      await client.cancelQueries({ queryKey: queryKeys.collectionLookup("parts") });
      finish({ collection: aCollectionNode({ id: 41, child_count: 0 }), ancestors: [] });
    });
    expect(client.getQueryData(queryKeys.collectionChildren(41))).toBeUndefined();
  });

  it("still reads children when the selected collection is not a leaf", async () => {
    stubs.lookupCollection.mockResolvedValue({
      collection: aCollectionNode({ id: 41, child_count: 1 }),
      ancestors: [],
    });
    const { result } = renderHook(
      () => {
        const lookup = useCollectionLookup("parts");
        return useCollectionChildren(lookup.data?.collection.id ?? null, {
          enabled: lookup.data !== undefined,
        });
      },
      { wrapper: wrapper({ staleTime: 30_000 }) },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.listCollectionChildren).toHaveBeenCalledTimes(1);
    expect(result.current.data?.pages[0].items).toEqual([aCollectionNode()]);
  });

  it("resolves a selected collection by path", async () => {
    const { result } = renderHook(() => useCollectionLookup("parts"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.lookupCollection).toHaveBeenCalledTimes(1);
    expect(stubs.lookupCollection).toHaveBeenCalledWith("parts", {
      signal: expect.any(AbortSignal),
    });
    expect(result.current.data?.collection.path).toBe("parts");
  });

  it("searches collections at the caller's required role", async () => {
    const { result } = renderHook(() => useCollectionSearch("bracket", "edit"), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.searchCollections).toHaveBeenCalledTimes(1);
    expect(stubs.searchCollections).toHaveBeenCalledWith("bracket", "edit", null, undefined, {
      signal: expect.any(AbortSignal),
    });
  });

  it("resolves a saved collection by id", async () => {
    const { result } = renderHook(() => useCollectionLookupById(1), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.collection.id).toBe(1);
    expect(stubs.lookupCollectionById).toHaveBeenCalledWith(1, { signal: expect.any(AbortSignal) });
  });

  it("leaves id lookup idle without a collection", () => {
    const { result } = renderHook(() => useCollectionLookupById(null), { wrapper: wrapper() });
    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.lookupCollectionById).not.toHaveBeenCalled();
  });

  it("loads the tag catalog", async () => {
    const { result } = renderHook(() => useTags(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.listTags).toHaveBeenCalledWith({});
  });
});

describe("resource hooks", () => {
  it("loads the resource catalogs", async () => {
    const pp = renderHook(() => usePrinterProfiles(), { wrapper: wrapper() });
    await waitFor(() => expect(pp.result.current.isSuccess).toBe(true));
    expect(stubs.listPrinterProfiles).toHaveBeenCalledWith({
      signal: expect.any(AbortSignal),
    });

    const fp = renderHook(() => useFilamentProfiles(), { wrapper: wrapper() });
    await waitFor(() => expect(fp.result.current.isSuccess).toBe(true));
    expect(stubs.listFilamentProfiles).toHaveBeenCalledWith({
      signal: expect.any(AbortSignal),
    });

    const vs = renderHook(() => useVaultStats(), { wrapper: wrapper() });
    await waitFor(() => expect(vs.result.current.isSuccess).toBe(true));
    expect(stubs.getVaultStats).toHaveBeenCalledWith({});
  });
});

describe("usePrinters enabled gate", () => {
  it("cancels the canonical printer choice read on disposal", async () => {
    const response = Promise.withResolvers<Awaited<ReturnType<QueryApi["listPrinters"]>>>();
    let signal: AbortSignal | undefined;
    stubs.listPrinters.mockImplementationOnce((_group, options) => {
      signal = options?.signal;
      return response.promise;
    });
    const app = renderHook(() => usePrinters(), { wrapper: wrapper() });
    await waitFor(() => expect(signal).toBeDefined());
    app.unmount();
    expect(signal?.aborted).toBe(true);
    response.resolve([printer]);
  });
  it("fetches when enabled by default", async () => {
    const { result } = renderHook(() => usePrinters(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([printer]);
    expect(stubs.listPrinters).toHaveBeenCalledWith(undefined, {
      signal: expect.any(AbortSignal),
    });
  });

  it("does NOT fetch when enabled is false", async () => {
    const { result } = renderHook(() => usePrinters({ enabled: false }), {
      wrapper: wrapper(),
    });
    // Disabled queries never run their queryFn; they sit pending with no data.
    await new Promise((r) => setTimeout(r, 20));
    expect(stubs.listPrinters).not.toHaveBeenCalled();
    expect(result.current.data).toBeUndefined();
    expect(result.current.fetchStatus).toBe("idle");
  });
});

describe("filter query continuity", () => {
  it("keeps outliner data mounted while changed filters refetch", async () => {
    const firstModels = [
      aOutlinerModel({
        id: 1,
        name: "Drawer Housing",
        collection: null,
        collection_id: null,
        collection_label: null,
      }),
    ];
    const filteredModels = [
      aOutlinerModel({
        id: 2,
        name: "PLA Bracket",
        collection: null,
        collection_id: null,
        collection_label: null,
      }),
    ];
    let resolveFiltered!: (value: OutlinerModelRead[]) => void;
    stubs.listOutlinerModels.mockResolvedValueOnce(firstModels).mockImplementationOnce(
      () =>
        new Promise<OutlinerModelRead[]>((resolve) => {
          resolveFiltered = resolve;
        }),
    );

    const { result, rerender } = renderHook(
      ({ filtered }) => useOutlinerModels({ material_type: filtered ? ["PLA"] : undefined }, 500),
      { initialProps: { filtered: false }, wrapper: wrapper() },
    );

    await waitFor(() => expect(result.current.data).toEqual(firstModels));
    rerender({ filtered: true });
    await waitFor(() => expect(stubs.listOutlinerModels).toHaveBeenCalledTimes(2));

    expect(result.current.data).toEqual(firstModels);
    expect(result.current.isLoading).toBe(false);
    resolveFiltered(filteredModels);
    await waitFor(() => expect(result.current.data).toEqual(filteredModels));
  });

  it("keeps facet groups mounted while changed filters refetch", async () => {
    const firstFacets: ModelFacetsRead = {
      ...emptyFacets(),
      file_type: [{ value: "stl", count: 2 }],
      material_type: [{ value: "PLA", count: 2 }],
    };
    let resolveFiltered!: (value: ModelFacetsRead) => void;
    stubs.getModelFacets.mockResolvedValueOnce(firstFacets).mockImplementationOnce(
      () =>
        new Promise<ModelFacetsRead>((resolve) => {
          resolveFiltered = resolve;
        }),
    );

    const { result, rerender } = renderHook(
      ({ filtered }) => useModelFacets({ material_type: filtered ? ["PLA"] : undefined }),
      { initialProps: { filtered: false }, wrapper: wrapper() },
    );

    await waitFor(() => expect(result.current.data).toEqual(firstFacets));
    rerender({ filtered: true });
    await waitFor(() => expect(stubs.getModelFacets).toHaveBeenCalledTimes(2));

    expect(result.current.data).toEqual(firstFacets);
    expect(result.current.isLoading).toBe(false);
    resolveFiltered({ ...firstFacets, file_type: [{ value: "stl", count: 1 }] });
    await waitFor(() => expect(result.current.data?.file_type[0].count).toBe(1));
  });
});

describe("server-owned Model pagination", () => {
  it("sends the sort and only requests the next cursor on demand", async () => {
    stubs.listModelPage
      .mockResolvedValueOnce({
        items: [makeListItem(1, "First")],
        next_cursor: "cursor-2",
        total: 2,
      })
      .mockResolvedValueOnce({
        items: [makeListItem(2, "Second")],
        next_cursor: null,
        total: 2,
      });

    const { result } = renderHook(
      () => useModelList({ material_type: ["PLA"] }, 1, "success-desc"),
      { wrapper: wrapper() },
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.listModelPage).toHaveBeenCalledTimes(1);
    expect(stubs.listModelPage).toHaveBeenNthCalledWith(1, {
      material_type: ["PLA"],
      limit: 1,
      sort: "success-desc",
      cursor: undefined,
    });

    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(stubs.listModelPage).toHaveBeenCalledTimes(1);

    await act(async () => {
      await result.current.fetchNextPage();
    });
    expect(stubs.listModelPage).toHaveBeenNthCalledWith(2, {
      material_type: ["PLA"],
      limit: 1,
      sort: "success-desc",
      cursor: "cursor-2",
    });
  });

  it("does not request outliner leaves while disabled", async () => {
    const { result } = renderHook(() => useOutlinerModels({}, 500, { enabled: false }), {
      wrapper: wrapper(),
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.listOutlinerModels).not.toHaveBeenCalled();
  });
});

describe("folder navigation", () => {
  function aMultipartModel(id: number, name: string): MultipartModelListItem {
    return {
      edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      edit_version: 1,
      id,
      name,
      slug: name.toLowerCase(),
      description: null,
      collection: "parts",
      collection_id: 1,
      collection_label: "Parts",
      part_count: 1,
      available_part_count: 1,
      model_count: 1,
      guide_count: 0,
      cover_model_id: null,
      cover_image_url: null,
      cover_image_uploaded: false,
      cover_thumbnail_url: null,
      member_model_ids: [id],
      tags: [],
      starred: false,
      effective_role: "admin",
      updated_at: TIMESTAMP,
    };
  }

  it("keeps the previous folder's multipart list while the next one loads", async () => {
    // Dropping it flips the grid to its first-load skeleton on every folder.
    const parts = [aMultipartModel(1, "Rack")];
    let resolveNext!: (value: MultipartModelListItem[]) => void;
    stubs.listMultipartModels.mockResolvedValueOnce(parts).mockImplementationOnce(
      () =>
        new Promise<MultipartModelListItem[]>((resolve) => {
          resolveNext = resolve;
        }),
    );

    const { result, rerender } = renderHook(
      ({ collection }) => useMultipartModels({ collection, direct: true }),
      { initialProps: { collection: "parts" }, wrapper: wrapper() },
    );
    await waitFor(() => expect(result.current.data).toEqual(parts));
    rerender({ collection: "parts/rack" });
    await waitFor(() => expect(stubs.listMultipartModels).toHaveBeenCalledTimes(2));

    expect(result.current.data).toEqual(parts);
    expect(result.current.isLoading).toBe(false);
    resolveNext([]);
    await waitFor(() => expect(result.current.data).toEqual([]));
  });

  it("reads a folder's readme text", async () => {
    stubs.getCollectionReadme.mockResolvedValue({ readme: "# Rack", ...anEditingBase() });

    const { result } = renderHook(() => useCollectionReadme(5), { wrapper: wrapper() });

    await waitFor(() => expect(result.current.data?.readme).toBe("# Rack"));
    expect(stubs.getCollectionReadme).toHaveBeenCalledWith(5, { signal: expect.any(AbortSignal) });
  });

  it("does not request a description without a selected folder", () => {
    const { result } = renderHook(() => useCollectionReadme(null), { wrapper: wrapper() });

    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.getCollectionReadme).not.toHaveBeenCalled();
  });

  it("does not request a readme while disabled", async () => {
    const { result } = renderHook(() => useCollectionReadme(5, { enabled: false }), {
      wrapper: wrapper(),
    });

    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.fetchStatus).toBe("idle");
    expect(stubs.getCollectionReadme).not.toHaveBeenCalled();
  });

  /** Warm through the prefetcher, then mount `read` on the same cache. */
  async function warmThenRead<T>(
    warm: (prefetch: ReturnType<typeof useLibraryPrefetch>) => Promise<void>,
    read: () => T,
  ) {
    const shared = wrapper({ staleTime: 30_000 });
    const warmer = renderHook(() => useLibraryPrefetch(), { wrapper: shared });
    await act(() => warm(warmer.result.current));
    return renderHook(read, { wrapper: shared }).result;
  }

  it("serves a warmed model page to the grid without another request", async () => {
    const page: ModelPageRead = { items: [makeListItem(1, "Rack")], next_cursor: null, total: 1 };
    stubs.listModelPage.mockResolvedValue(page);
    const filters = { collection: "parts", direct: true };

    const result = await warmThenRead(
      (prefetch) => prefetch.modelList(filters, 60, "date-desc"),
      () => useModelList(filters, 60, "date-desc"),
    );

    expect(result.current.data?.pages).toEqual([page]);
    expect(stubs.listModelPage).toHaveBeenCalledTimes(1);
  });

  it("serves a warmed multipart list without another request", async () => {
    const parts = [aMultipartModel(1, "Rack")];
    stubs.listMultipartModels.mockResolvedValue(parts);
    const filters = { collection: "parts", direct: true, limit: 500 };

    const result = await warmThenRead(
      (prefetch) => prefetch.multipartModels(filters),
      () => useMultipartModels(filters),
    );

    expect(result.current.data).toEqual(parts);
    expect(stubs.listMultipartModels).toHaveBeenCalledTimes(1);
  });

  it("serves warmed facets without another request", async () => {
    const facets = { ...emptyFacets(), material_type: [{ value: "PLA", count: 1 }] };
    stubs.getModelFacets.mockResolvedValue(facets);
    const filters = { collection: "parts", direct: true };

    const result = await warmThenRead(
      (prefetch) => prefetch.modelFacets(filters),
      () => useModelFacets(filters),
    );

    expect(result.current.data).toEqual(facets);
    expect(stubs.getModelFacets).toHaveBeenCalledTimes(1);
  });

  it("serves a warmed readme without another request", async () => {
    stubs.getCollectionReadme.mockResolvedValue({ readme: "# Rack", ...anEditingBase() });

    const result = await warmThenRead(
      (prefetch) => prefetch.collectionReadme(5),
      () => useCollectionReadme(5),
    );

    expect(result.current.data?.readme).toBe("# Rack");
    expect(stubs.getCollectionReadme).toHaveBeenCalledTimes(1);
  });

  it("does not re-request a folder warmed moments ago", async () => {
    // Moving the pointer back and forth over a folder must not hammer the server.
    const filters = { collection: "parts", direct: true };
    const shared = wrapper({ staleTime: 30_000 });
    const { result } = renderHook(() => useLibraryPrefetch(), { wrapper: shared });

    await act(() => result.current.modelList(filters, 60, "date-desc"));
    await act(() => result.current.modelList(filters, 60, "date-desc"));

    expect(stubs.listModelPage).toHaveBeenCalledTimes(1);
  });
});

describe("canonical Vault configuration reader", () => {
  it("retains default enabled behavior through the injected reader", async () => {
    const { result } = renderHook(() => useVaultConfig(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stubs.getVaultConfig).toHaveBeenCalledWith({
      signal: expect.any(AbortSignal),
    });
  });
  it("does not read administrator configuration while disabled", () => {
    renderHook(() => useVaultConfig({ enabled: false }), { wrapper: wrapper() });
    expect(stubs.getVaultConfig).not.toHaveBeenCalled();
  });
  it("shares one request between configuration consumers", async () => {
    const { result } = renderHook(() => [useVaultConfig(), useVaultConfig()], {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.every((query) => query.isSuccess)).toBe(true));
    expect(stubs.getVaultConfig).toHaveBeenCalledTimes(1);
  });
});

describe("collection query cancellation", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    { label: "children", useRead: () => useCollectionChildren(null) },
    { label: "path lookup", useRead: () => useCollectionLookup("parts") },
    { label: "id lookup", useRead: () => useCollectionLookupById(1) },
    { label: "search", useRead: () => useCollectionSearch("bracket", "edit") },
    { label: "README", useRead: () => useCollectionReadme(1) },
  ])("aborts the obsolete collection HTTP read: $label", async ({ useRead }) => {
    const headers = Promise.withResolvers<Response>();
    const fetchMock = vi.fn<typeof fetch>().mockReturnValue(headers.promise);
    vi.stubGlobal("fetch", fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = renderHook(
      () => {
        useRead();
      },
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    try {
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
      const signal = fetchMock.mock.calls[0][1]?.signal;
      expect(signal?.aborted).toBe(false);
      await act(() => client.cancelQueries());
      expect(signal?.aborted).toBe(true);
    } finally {
      view.unmount();
      client.clear();
      // Complete the held boundary even on the unfixed path; no work leaks
      // into the next parameter case. Cancellation must precede these headers.
      headers.resolve(new Response(null, { status: 204 }));
      await headers.promise;
    }
  });
});
