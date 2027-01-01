import { multipartDetailOptions } from "@/features/library/multipart";
import { vaultConfigOptions } from "@/lib/queries/settings-config";
import { filamentProfilesOptions, printerProfilesOptions } from "@/lib/queries/profiles";
import { printStatisticsOptions } from "@/lib/queries/statistics";
import { markStartup } from "@/lib/startup-timing";

import {
  listOutlinerCollections,
  listOutlinerEntries,
  searchOutliner,
  restoreOutliner,
} from "@/lib/api/outliner";
import type { OutlinerParams, OutlinerRestoreParams, OutlinerRestoreRead } from "@/types/outliner";
import { createContext, useCallback, useContext, useMemo, useSyncExternalStore } from "react";
import {
  infiniteQueryOptions,
  keepPreviousData,
  queryOptions,
  skipToken,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import type { InfiniteData, QueryClient, QueryKey } from "@tanstack/react-query";

import {
  getCollectionReadme,
  getPrintStatistics,
  getDashboard,
  getFleetSummary,
  getFleetSpoolLevels,
  getModelFacets,
  getSpoolmanStatus,
  getVaultConfig,
  getVaultStats,
  listFilamentProfiles,
  listFleetQueue,
  listModelPage,
  listMultipartModelCandidates,
  listMultipartModels,
  getMultipartModel,
  listOutlinerModels,
  listPrinterProfiles,
  listPrinters,
  listSpools,
  listTags,
  listCollectionChildren,
  lookupCollection,
  lookupCollectionById,
  searchCollections,
} from "@/lib/api";
import { queryKeys } from "@/lib/query-client";
import type { StatsRange } from "@/lib/stats-range";
import { ApiError, parseApiError } from "@/lib/errors";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { EditingBase } from "@/types/editing";
import type {
  CollectionLookupRead,
  CollectionPage,
  CollectionReadmeRead,
  CollectionRole,
  FleetSummary,
  FleetSpoolLevels,
  ListModelsParams,
  ModelPageRead,
  ModelSort,
  ModelFacetsRead,
  MultipartModelCandidate,
  MultipartModelListItem,
  OutlinerModelRead,
  PrintJobRead,
  SpoolRead,
  SpoolmanStatus,
  TagRead,
  VaultStatsRead,
} from "@/types";

/**
 * Query hooks for the shared, read-only taxonomy lists.
 *
 * These were previously fetched into local `useState` in ~5 places; now they
 * share one TanStack Query cache entry, dedupe in-flight requests, and
 * revalidate on window focus. Mutations go through the api layer, whose keyed
 * feature-owned invalidation busts these after a
 * create/move/delete, so they refetch automatically.
 *
 * JSON transport always reads the network; Query owns reuse and freshness.
 */

/**
 * The api-layer reads these hooks depend on, gathered into one collaborator.
 *
 * Every production render uses `defaultQueryApi` — the context default — so no
 * provider is required. Tests wrap
 * the tree in `QueryApiProvider` to drive the hooks against an in-memory
 * implementation instead of intercepting this module's imports.
 */
export const defaultQueryApi = {
  listOutlinerCollections,
  listOutlinerEntries,
  searchOutliner,
  restoreOutliner,
  getCollectionReadme,
  getDashboard,
  getFleetSummary,
  getFleetSpoolLevels,
  getModelFacets,
  getPrintStatistics,
  getSpoolmanStatus,
  getVaultConfig,
  getVaultStats,
  listFilamentProfiles,
  listFleetQueue,
  listModelPage,
  listMultipartModelCandidates,
  listMultipartModels,
  getMultipartModel,
  listOutlinerModels,
  listPrinterProfiles,
  listPrinters,
  listSpools,
  listTags,
  listCollectionChildren,
  lookupCollection,
  lookupCollectionById,
  searchCollections,
};

export type QueryApi = typeof defaultQueryApi;

const QueryApiContext = createContext<QueryApi>(defaultQueryApi);

/** Swaps the api implementation the hooks below call. */
export const QueryApiProvider = QueryApiContext.Provider;

export function useQueryApi(): QueryApi {
  return useContext(QueryApiContext);
}

function collectionReadmeOptions(api: QueryApi, collectionId: number | null) {
  return queryOptions<CollectionReadmeRead>({
    queryKey: queryKeys.collectionReadme(collectionId),
    queryFn:
      collectionId === null
        ? skipToken
        : ({ signal }) => api.getCollectionReadme(collectionId, { signal }),
  });
}

/**
 * One level of the collection tree, a page at a time: `parentId` null is the
 * caller's top level. Loaded only while `enabled` (a row that is open), so the
 * tree fetches what the user expands and nothing else.
 */
export function useCollectionChildren(parentId: number | null, options?: { enabled?: boolean }) {
  const api = useQueryApi();
  return useInfiniteQuery({
    queryKey: queryKeys.collectionChildren(parentId),
    queryFn: ({ pageParam, signal }) =>
      api.listCollectionChildren(parentId, pageParam, undefined, { signal }),
    initialPageParam: null,
    getNextPageParam: (page: CollectionPage) => page.next_cursor,
    enabled: options?.enabled ?? true,
  });
}

/**
 * An authorized leaf already proves the entire child page is empty. Seed the
 * ordinary Query entry, so navigation avoids a serial redundant read while
 * mutations/focus still use its normal invalidation and freshness.
 */
function publishEmptyChildPage(client: QueryClient, lookup: CollectionLookupRead) {
  if (lookup.collection.child_count !== 0) return;
  client.setQueryData<InfiniteData<CollectionPage, string | null>>(
    queryKeys.collectionChildren(lookup.collection.id),
    (existing) => existing ?? { pages: [{ items: [], next_cursor: null }], pageParams: [null] },
  );
}

/** Shared lookup and empty child-page publication for observers and explicit navigation. */
export function collectionLookupOptions(
  path: string | null,
  client: QueryClient,
  api: Pick<QueryApi, "lookupCollection"> = defaultQueryApi,
) {
  return queryOptions<CollectionLookupRead>({
    queryKey: queryKeys.collectionLookup(path),
    queryFn: async ({ signal }) => {
      if (path === null || path === "") throw new Error("Collection lookup requires a path");
      const lookup = await api.lookupCollection(path, { signal });
      signal.throwIfAborted();
      publishEmptyChildPage(client, lookup);
      return lookup;
    },
  });
}

/** Resolve a selected identity when available; legacy paths remain bounded lookups. */
export function useCollectionLookup(path: string | null, id: number | null = null) {
  const api = useQueryApi();
  const client = useQueryClient();
  return useQuery({
    ...(id === null
      ? collectionLookupOptions(path, client, api)
      : collectionLookupByIdOptions(id, client, api)),
    enabled: path !== null && path !== "",
    placeholderData: keepPreviousData,
  });
}

/** Resolve a saved identity through the bounded authorized lookup endpoint. */
export function collectionLookupByIdOptions(
  id: number | null,
  client: QueryClient,
  api: Pick<QueryApi, "lookupCollectionById"> = defaultQueryApi,
) {
  return queryOptions<CollectionLookupRead>({
    queryKey: queryKeys.collectionLookupById(id),
    queryFn: async ({ signal }) => {
      if (id === null) throw new Error("Collection lookup requires an id");
      const lookup = await api.lookupCollectionById(id, { signal });
      signal.throwIfAborted();
      publishEmptyChildPage(client, lookup);
      return lookup;
    },
  });
}

/** A saved collection id and its named path; idle while no id is selected. */
export function useCollectionLookupById(id: number | null) {
  const api = useQueryApi();
  const client = useQueryClient();
  return useQuery({
    ...collectionLookupByIdOptions(id, client, api),
    enabled: id !== null,
  });
}

/**
 * Collections whose name contains `query`, held at `minRole` or above — for
 * pickers and the tree's name filter. The caller debounces `query`.
 */
export function useCollectionSearch(
  query: string,
  minRole: CollectionRole = "view",
  options?: { enabled?: boolean },
) {
  const api = useQueryApi();
  return useInfiniteQuery({
    queryKey: queryKeys.collectionSearch(query, minRole),
    queryFn: ({ pageParam, signal }) =>
      api.searchCollections(query, minRole, pageParam, undefined, { signal }),
    initialPageParam: null,
    getNextPageParam: (page: CollectionPage) => page.next_cursor,
    enabled: options?.enabled ?? true,
    placeholderData: keepPreviousData,
  });
}

/**
 * A folder's readme, cached per folder so revisiting one costs no request.
 * Disable it for a folder whose `has_readme` is false — most have none.
 */
export function useCollectionReadme(collectionId: number | null, options?: { enabled?: boolean }) {
  const api = useQueryApi();
  return useQuery({
    ...collectionReadmeOptions(api, collectionId),
    enabled: options?.enabled ?? true,
  });
}

export function useTags(options?: { enabled?: boolean }) {
  const api = useQueryApi();
  return useQuery<TagRead[]>({
    queryKey: queryKeys.tags,
    enabled: options?.enabled,
    queryFn: () => api.listTags({}),
  });
}

/**
 * Same shared-cache treatment for the other read-mostly resources that were
 * each fetched into local `useState` per component. Feature commands
 * invalidate these by key, so a printer
 * added on one screen shows up on every other without a manual reload.
 *
 * Query is the sole freshness owner; the transport consumes the signal.
 */
export function printersOptions(api: Pick<QueryApi, "listPrinters"> = defaultQueryApi) {
  return queryOptions({
    queryKey: queryKeys.printers,
    queryFn: ({ signal }) => api.listPrinters(undefined, { signal }),
  });
}

export function usePrinters(options?: {
  enabled?: boolean;
  staleTime?: number;
  refetchOnMount?: boolean | "always";
  refetchInterval?: number;
  refetchOnWindowFocus?: boolean | "always";
}) {
  const api = useQueryApi();
  return useQuery({
    ...printersOptions(api),
    ...options,
  });
}

export function useFleetQueue<T = PrintJobRead[]>(options?: {
  select?: (jobs: PrintJobRead[]) => T;
  refetchInterval?: number;
  historyLimit?: number;
  enabled?: boolean;
}) {
  const api = useQueryApi();
  const historyLimit = options?.historyLimit ?? 20;
  return useQuery<PrintJobRead[], Error, T>({
    select: options?.select,
    queryKey: [...queryKeys.fleetQueue, historyLimit],
    queryFn: ({ signal }) => api.listFleetQueue(historyLimit, 0, { signal }),
    enabled: options?.enabled ?? true,
    refetchInterval: options?.refetchInterval,
  });
}

export function useFleetSummary(options?: { enabled?: boolean; refetchInterval?: number }) {
  const api = useQueryApi();
  return useQuery<FleetSummary>({
    queryKey: queryKeys.fleetSummary,
    queryFn: ({ signal }) => api.getFleetSummary({ signal }),
    enabled: options?.enabled ?? true,
    refetchInterval: options?.refetchInterval,
  });
}

/** The server caches Spoolman for a minute, so polling faster gains nothing. */
export const FLEET_SPOOL_LEVELS_REFRESH_MS = 60_000;

export function useFleetSpoolLevels(options?: { enabled?: boolean }) {
  const api = useQueryApi();
  return useQuery<FleetSpoolLevels>({
    queryKey: queryKeys.fleetSpoolLevels,
    queryFn: ({ signal }) => api.getFleetSpoolLevels({ signal }),
    enabled: options?.enabled ?? true,
    staleTime: FLEET_SPOOL_LEVELS_REFRESH_MS / 2,
    refetchInterval: FLEET_SPOOL_LEVELS_REFRESH_MS,
  });
}

export function usePrinterProfiles() {
  const api = useQueryApi();
  return useQuery(printerProfilesOptions(api.listPrinterProfiles));
}

export function useFilamentProfiles() {
  const api = useQueryApi();
  return useQuery(filamentProfilesOptions(api.listFilamentProfiles));
}

export function useVaultStats(enabled = true) {
  const api = useQueryApi();
  return useQuery<VaultStatsRead>({
    queryKey: queryKeys.vaultStats,
    queryFn: () => api.getVaultStats({}),
    enabled,
  });
}

export interface MultipartModelListFilters {
  collection?: string;
  direct?: boolean;
  q?: string;
  tag?: string[];
  favorites?: boolean;
  limit?: number;
  offset?: number;
}

function multipartModelsOptions(api: QueryApi, filters?: MultipartModelListFilters) {
  return queryOptions<MultipartModelListItem[]>({
    queryKey: [...queryKeys.multipartModels, "list", filters ?? {}],
    queryFn: () => api.listMultipartModels(filters),
  });
}

/**
 * Multipart list keyed by its filters. Like `useModelList`, it keeps the
 * previous result on screen while a new folder or search loads, so switching
 * folders never drops the grid back to its first-load skeleton.
 */
export function useMultipartModels(
  filters?: MultipartModelListFilters,
  options?: { enabled?: boolean },
) {
  const api = useQueryApi();
  return useQuery({
    ...multipartModelsOptions(api, filters),
    enabled: options?.enabled,
    placeholderData: keepPreviousData,
  });
}

export function useMultipartModel(id: number | null) {
  const api = useQueryApi();
  return useQuery(multipartDetailOptions(id, api.getMultipartModel));
}

export const MULTIPART_CANDIDATE_PAGE_SIZE = 48;

export function useMultipartModelCandidates(
  id: number | null,
  query: string,
  options?: { enabled?: boolean; collection?: string; offset?: number; direct?: boolean },
) {
  const api = useQueryApi();
  return useQuery<MultipartModelCandidate[]>({
    queryKey:
      id === null
        ? [...queryKeys.multipartModels, "candidates", "empty"]
        : [
            ...queryKeys.multipartCandidates(id, query),
            options?.collection,
            options?.offset ?? 0,
            options?.direct ?? false,
          ],
    queryFn: () => {
      if (id === null) return Promise.reject(new Error("Multipart model id is required"));
      return api.listMultipartModelCandidates(id, {
        q: query,
        limit: MULTIPART_CANDIDATE_PAGE_SIZE + 1,
        offset: options?.offset ?? 0,
        collection: options?.collection,
        direct: options?.direct,
      });
    },
    enabled: id !== null && (options?.enabled ?? true),
  });
}

export function usePrintStatistics(range: StatsRange) {
  const api = useQueryApi();
  return useQuery(printStatisticsOptions(range, api.getPrintStatistics));
}

export function useVaultConfig(options?: { enabled?: boolean; retry?: false }) {
  const api = useQueryApi();
  const read = { ...vaultConfigOptions(api.getVaultConfig), enabled: options?.enabled ?? true };
  return useQuery(options?.retry === false ? { ...read, retry: false } : read);
}

export function useSpoolmanStatus(options?: { enabled?: boolean }) {
  const result = useSpoolmanSettings(options?.enabled ?? true);
  // Refused settings cannot authorize the dependent inventory read.
  return stockRefusal(result.error) ? { ...result, data: undefined } : result;
}

// This state replaces old picker rows in their own cache entry. A manual
// Query write also replaces the state an in-flight read reverts to on cancel.
type PickerStock = SpoolRead[] | { kind: "unavailable"; error: Error };
const prepareStock = { queryKey: queryKeys.spools, exact: true } as const;
export const SPOOL_STOCK_MAX_AGE_MS = 5 * 60_000;
const expiredPickerStock = new ApiError(0, "materials.stale", "");

function pickerStockExpiresAt(updatedAt: number) {
  return updatedAt + SPOOL_STOCK_MAX_AGE_MS;
}

function pickerStockHasExpired(deadline: number) {
  return Date.now() >= deadline;
}

/** Read the eligible stock from the current session cache without starting a request. */
export function currentPickerStock(client: QueryClient): readonly SpoolRead[] | undefined {
  const settings = client.getQueryState<SpoolmanStatus>(queryKeys.spoolmanStatus);
  if (
    (!settings?.data?.enabled && !settings?.data?.local_inventory) ||
    stockRefusal(settings.error)
  )
    return undefined;
  const stock = client.getQueryState<PickerStock>(queryKeys.spools);
  const localTarget = settings.data.local_inventory
    ? `local-target-e${settings.data.edit_epoch}`
    : null;
  if (
    stock?.status === "success" &&
    Array.isArray(stock.data) &&
    stock.data.every((roll) =>
      localTarget
        ? roll.selection_target === localTarget
        : !roll.selection_target?.startsWith("local-target-e"),
    ) &&
    !pickerStockHasExpired(pickerStockExpiresAt(stock.dataUpdatedAt))
  )
    return stock.data;
  return undefined;
}

function capturePickerRead(client: QueryClient) {
  const query = client.getQueryCache().find<PickerStock>(prepareStock);
  return {
    query,
    promise: query?.promise,
    pending: query !== undefined && query.state.fetchStatus !== "idle",
    version: query?.state.dataUpdateCount,
  };
}

function withholdPickerStock(
  client: QueryClient,
  earlier: ReturnType<typeof capturePickerRead>,
  error: Error,
) {
  const current = capturePickerRead(client);
  if (!current.query || current.query !== earlier.query) return;
  const sameRequest = current.promise === earlier.promise;
  // A read already pending when Materials started can publish old rows
  // during confirmation. A newer read may still publish its own result.
  if (current.version !== earlier.version && !(sameRequest && earlier.pending)) return;
  if (sameRequest && current.pending) void client.cancelQueries(prepareStock);
  if (current.query.state.status !== "error" && current.query.state.data !== undefined)
    client.setQueryData<PickerStock>(queryKeys.spools, () => ({ kind: "unavailable", error }));
}

function clearPrepareStock(client: QueryClient, keepInactive = false) {
  const cache = client.getQueryCache();
  const stock = cache.find(prepareStock);
  if (!stock) return;
  // Reset observed entries in place so they lose old data without fetching
  // while disabled. A settings save keeps inactive entries for invalidation.
  if (!keepInactive && stock.getObserversCount() === 0) cache.remove(stock);
  else stock.reset();
}

function stockRefusal(error: Error | null | undefined): 401 | 403 | 412 | null {
  const { status } = parseApiError(error);
  return status === 401 || status === 403 || status === 412 ? status : null;
}

export function useMaterialsSpoolmanStatus(session: number) {
  return useSpoolmanSettings(true, session);
}

function useSpoolmanSettings(enabled: boolean, materialsSession?: number) {
  const api = useQueryApi();
  const client = useQueryClient();
  return useQuery({
    ...spoolmanStatusOptions(client, api.getSpoolmanStatus, materialsSession),
    enabled,
    ...(materialsSession !== undefined && { refetchOnMount: "always" as const }),
  });
}

export function spoolmanStatusOptions(
  client: QueryClient,
  read = getSpoolmanStatus,
  materialsSession?: number,
) {
  return queryOptions({
    queryKey: queryKeys.spoolmanStatus,
    retry: false,
    queryFn: async ({ signal }) => {
      const session = materialsSession ?? getSessionVersion();
      requireSessionVersion(session);
      const previous = client.getQueryState<SpoolmanStatus>(queryKeys.spoolmanStatus);
      const earlier = capturePickerRead(client);
      try {
        const current = await read({ signal });
        signal.throwIfAborted();
        requireSessionVersion(session);
        const configured =
          current.local_inventory || (current.enabled && Boolean(current.base_url));
        const changed = previous?.data && !sameSpoolmanSettings(current, previous.data);
        if (!configured || changed) {
          clearPrepareStock(client);
          // The ordinary list is unconditional. Replace it once for active
          // pickers after confirming the change. Materials confirms its own list.
          if (configured && materialsSession === undefined)
            void client.refetchQueries({ ...prepareStock, type: "active" });
        }
        return current;
      } catch (error) {
        signal.throwIfAborted();
        requireSessionVersion(session);
        const failure = parseApiError(error);
        if (stockRefusal(failure)) {
          clearPrepareStock(client);
        } else {
          if (previous?.error && stockRefusal(previous.error)) throw previous.error;
          if (
            previous?.data?.local_inventory ||
            (previous?.data?.enabled && previous.data.base_url)
          )
            withholdPickerStock(client, earlier, failure);
        }
        throw error;
      }
    },
  });
}

export function publishSpoolmanSettingsReceipt(client: QueryClient, row: SpoolmanStatus) {
  const previous = client.getQueryData<SpoolmanStatus>(queryKeys.spoolmanStatus);
  const publish =
    previous && previous.edit_epoch === row.edit_epoch && previous.edit_version <= row.edit_version;
  const configured = row.local_inventory || (row.enabled && Boolean(row.base_url));
  if (publish) {
    if (!configured || !sameSpoolmanSettings(row, previous)) clearPrepareStock(client, true);
    client.setQueryData(queryKeys.spoolmanStatus, row);
  }
  // Keep the ordinary list invalidation for inactive pickers. Materials
  // follows the published revision through its own conditional query key.
  void client.invalidateQueries({
    ...prepareStock,
    refetchType: publish && !configured ? "none" : "active",
  });
}

/** Spoolman inventory. Only fetched when the integration is enabled. */
export function useSpools(options?: { enabled?: boolean }) {
  const api = useQueryApi();
  const client = useQueryClient();
  const enabled = options?.enabled ?? true;
  const result = useQuery<PickerStock>({
    queryKey: queryKeys.spools,
    // A background retry would leave the last rows eligible for submission
    // after a failed refresh. Wait for a successful read to restore them.
    retry: false,
    queryFn: async ({ signal }) => {
      const previous = client.getQueryState(queryKeys.spools)?.error;
      try {
        return await api.listSpools(false, { signal });
      } catch (error) {
        signal.throwIfAborted();
        if (previous && stockRefusal(previous) && !stockRefusal(parseApiError(error)))
          throw previous;
        throw error;
      }
    },
    enabled,
    refetchOnMount: (query) =>
      query.state.data && !Array.isArray(query.state.data) ? "always" : true,
  });
  const deadline =
    enabled && result.isSuccess && Array.isArray(result.data)
      ? pickerStockExpiresAt(result.dataUpdatedAt)
      : null;
  const subscribeToExpiry = useCallback(
    (notify: () => void) => {
      if (deadline === null || pickerStockHasExpired(deadline)) return () => {};
      const timer = window.setTimeout(notify, Math.max(0, deadline - Date.now()));
      return () => window.clearTimeout(timer);
    },
    [deadline],
  );
  const expired = useSyncExternalStore(
    subscribeToExpiry,
    () => deadline !== null && pickerStockHasExpired(deadline),
    () => false,
  );

  if (result.isError) return { ...result, data: undefined };
  const unavailable =
    result.data && !Array.isArray(result.data)
      ? result.data.error
      : expired
        ? expiredPickerStock
        : undefined;
  if (unavailable) {
    return {
      ...result,
      data: undefined,
      error: unavailable,
      isSuccess: false,
      isError: true,
      isLoadingError: true,
      status: "error" as const,
    };
  }
  return { ...result, data: enabled ? currentPickerStock(client) : undefined };
}

type ConfirmedSpools =
  | { kind: "available"; rows: SpoolRead[]; readAt: number }
  | { kind: "refused"; status: 401 | 403 | 412 };

function sameSpoolmanSettings(current: EditingBase | undefined, base: EditingBase) {
  return current?.edit_epoch === base.edit_epoch && current.edit_version === base.edit_version;
}

function isCurrentSpoolmanSettings(client: QueryClient, base: EditingBase) {
  const settings = client.getQueryState<EditingBase>(queryKeys.spoolmanStatus);
  return !stockRefusal(settings?.error) && sameSpoolmanSettings(settings?.data, base);
}

export function useConfirmedSpools(session: number, base: EditingBase | null) {
  const api = useQueryApi();
  const client = useQueryClient();
  return useQuery<ConfirmedSpools>({
    queryKey: [...queryKeys.spools, "confirmed", session, base?.edit_epoch, base?.edit_version],
    queryFn: base
      ? async ({ signal }) => {
          requireSessionVersion(session);
          const earlier = capturePickerRead(client);
          try {
            const rows = await api.listSpools(false, { base, signal });
            signal.throwIfAborted();
            requireSessionVersion(session);
            const current = capturePickerRead(client);
            // A read already in flight can finish after confirmation starts
            // and still carry older stock. Leave a newer request alone.
            if (
              current.query &&
              current.query === earlier.query &&
              !stockRefusal(current.query.state.error) &&
              isCurrentSpoolmanSettings(client, base) &&
              current.promise === earlier.promise &&
              (earlier.pending || current.version === earlier.version)
            ) {
              clearPrepareStock(client);
              void client.refetchQueries({ ...prepareStock, type: "active" });
            }
            return { kind: "available", rows, readAt: Date.now() };
          } catch (error) {
            signal.throwIfAborted();
            requireSessionVersion(session);
            const failure = parseApiError(error);
            const status = stockRefusal(failure);
            // Refusal replaces the previous snapshot. Operational failures can
            // keep it for this same session and confirmed settings revision.
            if (status) {
              clearPrepareStock(client);
              return { kind: "refused", status };
            }
            if (isCurrentSpoolmanSettings(client, base))
              withholdPickerStock(client, earlier, failure);
            throw error;
          }
        }
      : skipToken,
    gcTime: 0,
    retry: false,
  });
}

/** Filters that key the model-list query (everything but pagination). */
export type ModelListFilters = Omit<ListModelsParams, "limit" | "offset">;

/** Facet counts stay mounted while a changed filter set is recomputed. */
function modelFacetsOptions(api: QueryApi, filters: ModelListFilters) {
  return queryOptions<ModelFacetsRead>({
    queryKey: [...queryKeys.models, "facets", filters],
    queryFn: ({ signal }) => api.getModelFacets(filters, { signal }),
  });
}

export function useModelFacets(filters: ModelListFilters, options?: { enabled?: boolean }) {
  const api = useQueryApi();
  return useQuery({
    ...modelFacetsOptions(api, filters),
    enabled: options?.enabled,
    placeholderData: keepPreviousData,
  });
}

/**
 * Paginated model grid, cached and keyed by its filters.
 *
 * Replaces the old hand-rolled `useEffect` + debounce + manual loading/`hasMore`
 * bookkeeping. Two wins for search responsiveness:
 *  - `placeholderData: keepPreviousData` keeps the current results on screen
 *    while the next query loads, so typing/clearing a search no longer blanks
 *    the grid (the "clunky" flash).
 *  - Results are cached per filter set, so backspacing to a query you just ran
 *    (or revisiting a folder) is instant instead of a fresh round-trip.
 *
 * Feature commands invalidate `["models"]`, which by
 * prefix-matching also busts every keyed list here.
 */
/** Opaque page cursor as issued by the API; `null` requests the first page. */
type ModelPageCursor = ModelPageRead["next_cursor"];

function modelListOptions(
  api: QueryApi,
  filters: ModelListFilters,
  pageSize: number,
  sort: ModelSort,
) {
  return infiniteQueryOptions<
    ModelPageRead,
    Error,
    InfiniteData<ModelPageRead>,
    QueryKey,
    ModelPageCursor
  >({
    queryKey: [...queryKeys.models, "list", filters, sort],
    queryFn: ({ pageParam }) => {
      markStartup("library-requests");
      return api.listModelPage({
        ...filters,
        limit: pageSize,
        sort,
        cursor: pageParam ?? undefined,
      });
    },
    initialPageParam: null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

export function useModelList(
  filters: ModelListFilters,
  pageSize: number,
  sort: ModelSort,
  enabled = true,
) {
  const api = useQueryApi();
  return useInfiniteQuery({
    ...modelListOptions(api, filters, pageSize, sort),
    enabled,
    placeholderData: keepPreviousData,
  });
}

/**
 * Warms the cache for a view the user is about to open (a folder under the
 * pointer), so the click lands on data that is already there. Each warmer takes
 * the same arguments as its hook and so fills exactly the entry the hook reads;
 * data still fresh under `staleTime` is not refetched.
 */
export function useLibraryPrefetch() {
  const api = useQueryApi();
  const client = useQueryClient();
  return useMemo(
    () => ({
      modelList: (filters: ModelListFilters, pageSize: number, sort: ModelSort) =>
        client.prefetchInfiniteQuery(modelListOptions(api, filters, pageSize, sort)),
      multipartModels: (filters?: MultipartModelListFilters) =>
        client.prefetchQuery(multipartModelsOptions(api, filters)),
      modelFacets: (filters: ModelListFilters) =>
        client.prefetchQuery(modelFacetsOptions(api, filters)),
      collectionReadme: (collectionId: number) =>
        client.prefetchQuery(collectionReadmeOptions(api, collectionId)),
    }),
    [api, client],
  );
}

/**
 * Flat, unpaginated model list that feeds the outliner tree. Mirrors the active
 * tag/printer filters but ignores the search query and pagination, so the tree
 * keeps showing every matching leaf.
 */
export function useOutlinerModels(
  filters: ModelListFilters,
  limit: number,
  options?: { enabled?: boolean },
) {
  const api = useQueryApi();
  return useQuery<OutlinerModelRead[]>({
    queryKey: [...queryKeys.models, "outliner", filters, limit],
    queryFn: () => api.listOutlinerModels({ ...filters, limit }),
    enabled: options?.enabled ?? true,
    placeholderData: keepPreviousData,
  });
}

export function useOutlinerCollections(params: OutlinerParams, enabled = true) {
  const api = useQueryApi();
  return useInfiniteQuery({
    queryKey: queryKeys.outlinerCollections(params),
    queryFn: ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) =>
      api.listOutlinerCollections({ ...params, cursor: pageParam ?? undefined }, signal),
    initialPageParam: null,
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    // A filter changes this key. Keep the rows that are on screen while the
    // new counts load, instead of emptying the tree and building it again.
    placeholderData: keepPreviousData,
  });
}
export function useOutlinerEntries(params: OutlinerParams, enabled = true) {
  const api = useQueryApi();
  return useInfiniteQuery({
    queryKey: queryKeys.outlinerEntries(params),
    queryFn: ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) =>
      api.listOutlinerEntries({ ...params, cursor: pageParam ?? undefined }, signal),
    initialPageParam: null,
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    placeholderData: keepPreviousData,
  });
}
export function useOutlinerSearch(params: OutlinerParams, enabled = true) {
  const api = useQueryApi();
  return useInfiniteQuery({
    queryKey: [...queryKeys.outliner, "search", params],
    queryFn: ({ pageParam, signal }: { pageParam: string | null; signal: AbortSignal }) =>
      api.searchOutliner({ ...params, cursor: pageParam ?? undefined }, signal),
    initialPageParam: null,
    getNextPageParam: (page) => page.next_cursor,
    enabled,
  });
}

const RESTORE_BRANCH_LIMIT = 16;
export function useOutlinerRestore(params: OutlinerRestoreParams, enabled = true) {
  const api = useQueryApi();
  const client = useQueryClient();
  const { expanded_paths, selected_path, ...scope } = params;
  return useQuery({
    // Selection only supplies an initial reveal. Sibling pages retain their
    // identity when returning from a Model; off-page selections use the
    // ordinary collection hook's separate reveal query.
    queryKey: [...queryKeys.outlinerRestore, scope, expanded_paths],
    queryFn: async ({ signal }) => {
      const result: OutlinerRestoreRead = { collections: [], entries: [] };
      // Every path is restored; the request bound is not a library-size cap.
      const batches = Math.max(1, Math.ceil(expanded_paths.length / RESTORE_BRANCH_LIMIT));
      for (let batch = 0; batch < batches; batch++) {
        const restored = await api.restoreOutliner(
          {
            ...scope,
            selected_path,
            expanded_paths: expanded_paths.slice(
              batch * RESTORE_BRANCH_LIMIT,
              (batch + 1) * RESTORE_BRANCH_LIMIT,
            ),
          },
          signal,
        );
        // An injected transport can finish after cancellation. Never seed such
        // a response, including after logout has cleared this user's cache.
        signal.throwIfAborted();
        result.collections.push(...restored.collections);
        result.entries.push(...restored.entries);
      }
      for (const { parent_id, page } of result.collections) {
        const key = queryKeys.outlinerCollections({ ...scope, parent_id: parent_id ?? undefined });
        client.setQueryData<InfiniteData<typeof page, string | null>>(
          key,
          (existing) => existing ?? { pages: [page], pageParams: [null] },
        );
      }
      for (const { collection_id, page } of result.entries) {
        const key = queryKeys.outlinerEntries({
          ...scope,
          collection_id: collection_id ?? undefined,
        });
        client.setQueryData<InfiniteData<typeof page, string | null>>(
          key,
          (existing) => existing ?? { pages: [page], pageParams: [null] },
        );
      }
      return result;
    },
    enabled,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    retry: false,
    // A filter re-keys the restoration; the tree stays up while it settles.
    placeholderData: keepPreviousData,
  });
}
