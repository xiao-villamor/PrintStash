import { useEffect } from "react";
import { useCollectionDestination } from "@/features/library/collection-navigation";
import { libraryReplacement, resolveLibraryNavigation } from "@/features/library/url";
import { rememberCollectionId } from "@/features/workshop-home/entry";
import { parseApiError } from "@/lib/errors";
import { discardRejectedVaultCollection, rememberVaultCollection } from "@/lib/last-collection";
import { usePathname, useRouter } from "@/lib/navigation";
import type { LibraryAddress } from "./use-library-address";

export type LibraryDestination = ReturnType<typeof useLibraryDestination>;

/**
 * The folder the URL names, resolved by one authorized lookup, and its canonical
 * address.
 *
 * `resolved` is the lookup's current answer, which may sit at another path after
 * a rename. `collection` is the folder at the URL's own path: null at the root
 * and while it is unresolved.
 */
export function useLibraryDestination(
  { collection: path, collectionId, params, searchParams }: LibraryAddress,
  verifiedId: number | null,
) {
  const lookup = useCollectionDestination(path, collectionId);
  const settled = !lookup.isFetching && !lookup.error;
  const resolved = settled ? lookup.data?.collection : undefined;
  const lookupStatus = lookup.error ? parseApiError(lookup.error).status : null;
  const refused = lookupStatus === 403 || lookupStatus === 404;
  useEffect(() => {
    if (verifiedId === null) return;
    if (path === null) rememberVaultCollection(verifiedId, null);
    else if (resolved) {
      rememberVaultCollection(verifiedId, resolved.path);
      rememberCollectionId(verifiedId, resolved.id);
    } else if (refused) {
      discardRejectedVaultCollection(verifiedId, path);
    }
  }, [resolved, refused, path, verifiedId]);
  const {
    href: canonicalHref,
    destinationHref,
    createCollectionRequested,
  } = resolveLibraryNavigation(params, collectionId, resolved);
  return {
    lookup,
    refused,
    resolved,
    collection: resolved && resolved.path === path ? resolved : null,
    visit: settled ? lookup.data : undefined,
    canonicalHref,
    destinationHref,
    createCollectionRequested,
    isCanonical:
      libraryReplacement({
        location: searchParams,
        href: canonicalHref,
        destinationHref,
        uploadRejected: false,
      }) === null,
  };
}

/** Replace an address the lookup or the reader's access has superseded. */
export function useCanonicalAddress(
  { searchParams }: LibraryAddress,
  { canonicalHref, destinationHref }: LibraryDestination,
  uploadRejected: boolean,
) {
  const router = useRouter();
  const pathname = usePathname();
  useEffect(() => {
    if (pathname !== "/") return;
    const replacement = libraryReplacement({
      location: searchParams,
      href: canonicalHref,
      destinationHref,
      uploadRejected,
    });
    if (replacement !== null) router.replace(replacement);
  }, [pathname, searchParams, canonicalHref, destinationHref, router, uploadRejected]);
}
