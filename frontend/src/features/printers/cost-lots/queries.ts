import { useInfiniteQuery, useQuery, type QueryClient } from "@tanstack/react-query";
import { listCostLotCandidates, listCostLots, readCostLot } from "@/lib/api/cost-lots";
import { getMultipartBuild } from "@/lib/api/multipart-builds";
import { ApiError } from "@/lib/errors";

export const lotKeys = {
  scope: (scope: string) => ["cost-lots", scope] as const,
  list: (scope: string) => [...lotKeys.scope(scope), "list"] as const,
  detail: (scope: string, id: number | null) => [...lotKeys.scope(scope), "detail", id] as const,
  candidates: (scope: string) => [...lotKeys.scope(scope), "candidates"] as const,
  build: (scope: string, id: number | null) => [...lotKeys.scope(scope), "build", id] as const,
};

const readPolicy = { retry: false, gcTime: 0, staleTime: 0 };

export interface LotAccess {
  scope: string;
  onDenied: () => void;
  active: () => boolean;
}

export function accessDenied(error: ApiError) {
  return error.status === 401 || error.status === 403;
}

async function authorizedRead<T>(read: Promise<T>, access: LotAccess, signal: AbortSignal) {
  try {
    const value = await read;
    if (!access.active()) throw new DOMException("cost_lot_access_retired", "AbortError");
    return value;
  } catch (error) {
    if (!signal.aborted && access.active() && error instanceof ApiError && accessDenied(error))
      access.onDenied();
    if (error instanceof ApiError) throw new ApiError(error.status, error.code, "");
    throw error;
  }
}

export function useCostLots(access: LotAccess) {
  return useInfiniteQuery({
    ...readPolicy,
    queryKey: lotKeys.list(access.scope),
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      authorizedRead(listCostLots(pageParam, signal), access, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
}

export function useCostLot(access: LotAccess, id: number | null) {
  return useQuery({
    ...readPolicy,
    queryKey: lotKeys.detail(access.scope, id),
    queryFn: ({ signal }) =>
      id === null ? null : authorizedRead(readCostLot(id, signal), access, signal),
    enabled: id !== null,
  });
}

export function useLotCandidates(access: LotAccess, search: string, id: number | null) {
  return useInfiniteQuery({
    ...readPolicy,
    queryKey: [...lotKeys.candidates(access.scope), search, id],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      authorizedRead(listCostLotCandidates(pageParam, search, id, signal), access, signal),
    getNextPageParam: (last) => last.next_cursor,
  });
}

export function useLotBuild(access: LotAccess, id: number | null) {
  return useQuery({
    ...readPolicy,
    queryKey: lotKeys.build(access.scope, id),
    queryFn: ({ signal }) =>
      id === null ? null : authorizedRead(getMultipartBuild(id, { signal }), access, signal),
    enabled: id !== null,
  });
}

export function clearLotReads(client: QueryClient, scope: string) {
  client.removeQueries({ queryKey: lotKeys.scope(scope) });
}
