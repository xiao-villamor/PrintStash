/** Public capability data belongs to its token, independently of private sessions. */
import { queryOptions, useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { createModelShare, getSharedModel, listModelShares, revokeShare } from "@/lib/api/share";
import { ApiError } from "@/lib/errors";
import { requireSessionVersion } from "@/lib/session-transport";
import type { ShareLinkCreate } from "@/types";

export function sharedModelOptions(token: string) {
  return queryOptions({
    queryKey: ["public-share", token],
    queryFn: ({ signal }) => getSharedModel(token, { signal }),
    retry: false,
    gcTime: 0,
  });
}

const PAGE_SIZE = 20;

export function useModelShares(modelId: number, session: number, open: boolean) {
  const client = useQueryClient();
  const queryKey = ["model-shares", session, open ? modelId : null] as const;
  const list = useInfiniteQuery({
    queryKey,
    initialPageParam: undefined,
    queryFn: async ({
      signal,
      pageParam,
    }: {
      signal: AbortSignal;
      pageParam: number | undefined;
    }) => {
      requireSessionVersion(session);
      const links = await listModelShares(modelId, {
        signal,
        limit: PAGE_SIZE + 1,
        beforeId: pageParam,
      });
      const items = links.slice(0, PAGE_SIZE);
      return { items, next: links.length > PAGE_SIZE ? items.at(-1)?.id : undefined };
    },
    getNextPageParam: (page) => page.next,
    select: (data) => data.pages.flatMap((page) => page.items),
    enabled: open,
    retry: false,
    staleTime: 0,
    gcTime: 0,
    networkMode: "always",
  });

  function refresh() {
    requireSessionVersion(session);
    void client.resetQueries({ queryKey, exact: true });
  }

  const accessLost = list.error instanceof ApiError && [401, 403, 404].includes(list.error.status);
  const retryPage = list.isFetchNextPageError && !accessLost;
  return {
    list: {
      data: list.isError && !retryPage ? undefined : list.data,
      error: list.error,
      isPending: list.isPending,
      isFetching: list.isFetching,
      isFetchingNextPage: list.isFetchingNextPage,
      hasNextPage: list.hasNextPage,
      fetchNextPage: list.fetchNextPage,
      retry: retryPage ? () => void list.fetchNextPage() : refresh,
    },
    async create(payload: ShareLinkCreate) {
      requireSessionVersion(session);
      const created = await createModelShare(modelId, payload);
      refresh();
      return created;
    },
    async revoke(id: number) {
      requireSessionVersion(session);
      const revoked = await revokeShare(id);
      refresh();
      return revoked;
    },
  };
}
