import { useEffect } from "react";

import { parseApiError } from "@/lib/errors";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { useCollectionLookupById } from "@/lib/queries";

export type SearchPlace = "ready" | "resolving" | "unavailable" | "failed";

/**
 * A search bounded to a folder keeps its identity, so a renamed folder is
 * followed and a reused path never answers for the folder that left it.
 */
export function useSearchPlace(id: number | null, path: string | null) {
  const router = useRouter();
  const params = useSearchParams();
  const lookup = useCollectionLookupById(id);
  const current = lookup.data?.collection.path ?? null;
  const moved = id !== null && current !== null && current !== path;
  useEffect(() => {
    if (!moved || current === null) return;
    const next = new URLSearchParams(params);
    next.set("c", current);
    router.replace(`/search?${next}`);
  }, [moved, current, params, router]);

  let place: SearchPlace = "ready";
  if (id !== null) {
    if (lookup.isError)
      place = [403, 404].includes(parseApiError(lookup.error).status) ? "unavailable" : "failed";
    else if (current === null || moved) place = "resolving";
  }
  return { place, retry: lookup.refetch };
}
