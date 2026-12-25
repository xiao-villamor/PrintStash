/** Public capability data belongs to its token, independently of private sessions. */
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { createModelShare, getSharedModel, listModelShares, revokeShare } from "@/lib/api/share";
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

export function useModelShares(modelId: number, session: number, open: boolean) {
  const client = useQueryClient();
  const queryKey = ["model-shares", session, open ? modelId : null] as const;
  const list = useQuery({
    queryKey,
    queryFn: ({ signal }) => {
      requireSessionVersion(session);
      return listModelShares(modelId, { signal });
    },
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

  return {
    list,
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
