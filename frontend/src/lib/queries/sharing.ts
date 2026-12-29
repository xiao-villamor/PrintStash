/** Shared Collections: the visitor's reads, kept per token, and the owner's links. */
import {
  infiniteQueryOptions,
  queryOptions,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  createCollectionShare,
  getPublicPrintRequest,
  getSharedCollection,
  getSharedCollectionModel,
  listCollectionShares,
  listSharedModels,
  revokeCollectionShare,
} from "@/lib/api/sharing";
import { ApiError } from "@/lib/errors";
import { PRINT_REQUESTS_KEY } from "@/lib/queries/print-request-summary";
import { requireSessionVersion } from "@/lib/session-transport";
import type { CollectionShareCreate, PrintRequestStatus } from "@/types/sharing";

/** The answer is final: asking again cannot make the link work. */
function linkRefused(error: Error): boolean {
  return error instanceof ApiError && [401, 403, 404, 410, 422].includes(error.status);
}

const visitorReads = {
  staleTime: 60_000,
  retry: (failures: number, error: Error) => !linkRefused(error) && failures < 1,
} as const;

export function sharedCollectionOptions(token: string) {
  return queryOptions({
    queryKey: ["shared-collection", token],
    queryFn: ({ signal }) => getSharedCollection(token, { signal }),
    ...visitorReads,
  });
}

export function sharedModelsOptions(token: string, search: string) {
  return infiniteQueryOptions({
    queryKey: ["shared-collection", token, "models", search],
    initialPageParam: undefined,
    queryFn: ({ signal, pageParam }: { signal: AbortSignal; pageParam: string | undefined }) =>
      listSharedModels(token, { search, cursor: pageParam }, { signal }),
    getNextPageParam: (page) => page.next_cursor,
    ...visitorReads,
  });
}

export function sharedCollectionModelOptions(token: string, model: string) {
  return queryOptions({
    queryKey: ["shared-collection", token, "model", model],
    queryFn: ({ signal }) => getSharedCollectionModel(token, model, { signal }),
    ...visitorReads,
  });
}

const SETTLED = new Set<PrintRequestStatus>(["ready", "declined"]);

export function publicPrintRequestOptions(token: string) {
  return queryOptions({
    queryKey: ["public-print-request", token],
    queryFn: ({ signal }) => getPublicPrintRequest(token, { signal }),
    retry: visitorReads.retry,
    refetchInterval: (query) =>
      query.state.data && !SETTLED.has(query.state.data.status) ? 30_000 : false,
  });
}

export function useCollectionShares(collectionId: number, session: number) {
  const client = useQueryClient();
  const queryKey = ["collection-shares", session, collectionId] as const;
  const list = useQuery({
    queryKey,
    queryFn: ({ signal }) => {
      requireSessionVersion(session);
      return listCollectionShares(collectionId, { signal });
    },
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
  function refresh() {
    requireSessionVersion(session);
    void client.invalidateQueries({ queryKey });
    void client.invalidateQueries({ queryKey: [...PRINT_REQUESTS_KEY, "summary"] });
  }
  return {
    list,
    async create(payload: CollectionShareCreate) {
      requireSessionVersion(session);
      const created = await createCollectionShare(collectionId, payload);
      refresh();
      return created;
    },
    async revoke(id: number) {
      requireSessionVersion(session);
      const revoked = await revokeCollectionShare(collectionId, id);
      refresh();
      return revoked;
    },
  };
}
