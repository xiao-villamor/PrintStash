import { useLocation } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import { collectionLookupByIdOptions } from "@/lib/queries";
import { readLastCollectionId } from "./entry";

export function useWorkshopCollection(read: boolean) {
  const { user, verified } = useAuth();
  const entryKey = useLocation({
    select: ({ pathname, state }) => (pathname === "/home" ? (state.__TSR_key ?? null) : null),
  });
  const userId = verified === true ? (user?.id ?? null) : null;
  const collectionId = entryKey !== null && userId !== null ? readLastCollectionId(userId) : null;
  const client = useQueryClient();
  const query = useQuery({
    ...collectionLookupByIdOptions(collectionId, client),
    // The title and href require authority from this Home visit. Shell
    // observers share the result, while the page owns its only request.
    queryKey: ["collections", "workshop-last", userId, entryKey, collectionId],
    enabled: read && collectionId !== null,
    gcTime: 0,
    staleTime: 0,
    retry: false,
  });
  const unavailable =
    query.isError && !(query.error instanceof ApiError && [403, 404].includes(query.error.status));
  return {
    query,
    unavailable,
    collection:
      collectionId !== null && query.isSuccess && !query.isFetching
        ? query.data?.collection
        : undefined,
  };
}
