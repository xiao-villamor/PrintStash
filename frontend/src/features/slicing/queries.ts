import {
  infiniteQueryOptions,
  queryOptions,
  type InfiniteData,
  type UseQueryResult,
} from "@tanstack/react-query";
import {
  getSlice,
  sliceHistory,
  slicingEngines,
  slicingProfiles,
  compareSlices,
} from "@/lib/api/slicing";
import type { SliceHistoryPage, SliceSummary } from "@/types/slicing";

export const statusKey = (id: string | null) => ["slicing", "requests", id] as const;
export const historyKey = (modelId: number) => ["slicing", "models", modelId] as const;

export function running(slice: SliceSummary | null | undefined) {
  return (
    slice?.stage === "queued" ||
    slice?.stage === "preparing" ||
    slice?.stage === "slicing" ||
    slice?.stage === "checking"
  );
}

export function previewable(slice: SliceSummary | null | undefined) {
  return Boolean(slice?.result && (slice.stage === "completed" || slice.stage === "saved"));
}

export type CatalogFailure = {
  retrying: boolean;
  onRetry: () => void;
} & ({ kind: "request"; error: Error } | { kind: "offline"; error: Error | null; name: string });

export function catalogFailure(
  query: Pick<UseQueryResult, "error" | "isFetching" | "refetch">,
): CatalogFailure | null {
  if (!query.error) return null;
  return {
    kind: "request",
    error: query.error,
    retrying: query.isFetching,
    onRetry: () => void query.refetch(),
  };
}

export function enginesOptions() {
  return queryOptions({
    queryKey: ["slicing", "engines"],
    queryFn: ({ signal }) => slicingEngines(signal),
    retry: false,
    staleTime: 30_000,
  });
}
export function catalogOptions(engineId: string | null) {
  return queryOptions({
    queryKey: ["slicing", "profiles", engineId],
    queryFn: ({ signal }) => {
      if (!engineId) throw new Error("slicing_unavailable");
      return slicingProfiles(engineId, signal);
    },
    enabled: engineId !== null,
    retry: false,
    staleTime: 30_000,
  });
}
export function statusOptions(id: string | null) {
  return queryOptions({
    queryKey: statusKey(id),
    queryFn: ({ signal }) => {
      if (!id) throw new Error("slicing_not_found");
      return getSlice(id, signal);
    },
    enabled: id !== null,
    retry: false,
    refetchInterval: (query) => (running(query.state.data) ? 1200 : false),
    staleTime: 0,
  });
}
export function historyOptions(modelId: number) {
  return infiniteQueryOptions<
    SliceHistoryPage,
    Error,
    InfiniteData<SliceHistoryPage>,
    ReturnType<typeof historyKey>,
    string | null
  >({
    queryKey: historyKey(modelId),
    initialPageParam: null,
    queryFn: ({ pageParam, signal }) => sliceHistory(modelId, pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) => page.items.some(running)) ? 3000 : false,
    staleTime: 0,
  });
}
export function comparisonOptions(left: string, right: string) {
  return queryOptions({
    queryKey: ["slicing", "compare", left, right],
    queryFn: ({ signal }) => compareSlices(left, right, signal),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}
