import { useSyncExternalStore } from "react";
import { useLocation } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import { useLastVaultHref, readVaultView } from "@/lib/last-collection";
import { collectionLookupByIdOptions } from "@/lib/queries";
import { readLastCollectionId, readStartupPage, STARTUP_PAGE_CHANGED } from "./entry";

function subscribeStartupPage(notify: () => void) {
  window.addEventListener("storage", notify);
  window.addEventListener(STARTUP_PAGE_CHANGED, notify);
  return () => {
    window.removeEventListener("storage", notify);
    window.removeEventListener(STARTUP_PAGE_CHANGED, notify);
  };
}

/** A native open-in-new-tab gesture must keep its explicit Library intent. */
export function useExplicitLibraryHref(href = "/") {
  const { user, verified } = useAuth();
  const startupPage = useSyncExternalStore(
    subscribeStartupPage,
    () => (verified === true && user ? readStartupPage(user.id) : "/"),
    () => "/",
  );
  return href === "/" && startupPage === "/home" ? "/?type=all" : href;
}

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

export function useWorkshopLibraryReturn() {
  const currentPath = useLocation({ select: ({ pathname }) => pathname });
  const storedHref = useLastVaultHref();
  const { user, verified } = useAuth();
  const { collection } = useWorkshopCollection(false);
  const params = new URLSearchParams();
  if (collection) {
    params.set("c", collection.path);
    params.set("cid", String(collection.id));
  }
  if (verified === true && user && readVaultView(user.id) === "docs") params.set("v", "docs");
  const homeReturn = params.size ? `/?${params}` : "/";
  return useExplicitLibraryHref(currentPath === "/home" ? homeReturn : storedHref);
}
