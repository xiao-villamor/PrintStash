import { useState } from "react";
import {
  hashKey,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { ancestorPaths } from "@/lib/collection-tree";
import { useOutlinerRestore } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import type { OutlinerCollectionPage, OutlinerParams } from "@/types/outliner";

export const EXPANDED_KEY = "ps-filter-expanded";

/** Session preferences are hints; malformed storage starts with a closed tree. */
export function readExpandedPaths(): Set<string> | null {
  try {
    const saved = sessionStorage.getItem(EXPANDED_KEY);
    if (!saved) return null;
    const parsed: unknown = JSON.parse(saved);
    return Array.isArray(parsed) ? new Set(parsed.map(String)) : null;
  } catch {
    return null;
  }
}

/** Folders opened outside the active path that a reload brings back. */
export const REMEMBERED_EXPANSIONS = 6;

/**
 * What a reload reopens: the folders on the way to the current collection,
 * always, plus the most recently opened of the others. The saved set keeps its
 * insertion order, so a folder opened or revealed later sorts later; without
 * the limit a long session restored a tree as tall as the whole library.
 */
export function restoredExpansions(
  saved: ReadonlySet<string> | null,
  ancestors: readonly string[],
  limit = REMEMBERED_EXPANSIONS,
): Set<string> {
  const onPath = new Set(ancestors);
  const others = [...(saved ?? [])].filter((path) => !onPath.has(path));
  return new Set([...others.slice(Math.max(0, others.length - limit)), ...ancestors]);
}

/**
 * Paths of the folders some cached tree level of this scope already lists.
 *
 * Such a folder's own level is read by its id, so only the unknown ones need
 * the batched restoration.
 */
export function knownOutlinerPaths(client: QueryClient, params: OutlinerParams): Set<string> {
  const { parent_id: _parent, reveal_id: _reveal, cursor: _cursor, ...scope } = params;
  const scopeHash = hashKey([scope]);
  const known = new Set<string>();
  const levels = client.getQueriesData<InfiniteData<OutlinerCollectionPage>>({
    queryKey: [...queryKeys.outliner, "collections"],
  });
  for (const [key, data] of levels) {
    // SAFETY: `queryKeys.outlinerCollections` builds every key under
    // ["outliner", "collections"], and its third element is the level's params.
    const { parent_id: _p, reveal_id: _r, cursor: _c, ...levelScope } = key[2] as OutlinerParams;
    if (hashKey([levelScope]) !== scopeHash) continue;
    for (const page of data?.pages ?? []) {
      for (const node of page.items) known.add(node.path);
      if (page.revealed) known.add(page.revealed.path);
    }
  }
  return known;
}

/**
 * The drawer and visible tree share one restoration for each history entry.
 *
 * Restoration batches the levels of folders the tree does not know yet, as on
 * a reload. Opening a folder the tree already lists restores nothing: it would
 * reread every expanded level, discard the pages already cached and, while
 * pending, pause every level so the stale ones refetch when it ends.
 */
export function useOutlinerRestoration(
  params: OutlinerParams,
  selectedCollection: string | null,
  enabled: boolean,
  expanded?: ReadonlySet<string>,
) {
  const location = useLocation();
  const client = useQueryClient();
  const snapshot = () => {
    const known = knownOutlinerPaths(client, params);
    return {
      entry: location.state.__TSR_key,
      expanded_paths: [
        ...new Set([
          ...(expanded ?? readExpandedPaths() ?? []),
          ...ancestorPaths(selectedCollection ?? ""),
        ]),
      ]
        .filter((path) => path && !known.has(path))
        .sort(),
      selected_path: selectedCollection,
    };
  };
  const [target, setTarget] = useState(snapshot);
  if (target.entry !== location.state.__TSR_key) setTarget(snapshot());
  const { entry: _entry, ...restoreParams } = target;
  const restoreEnabled = enabled && restoreParams.expanded_paths.length > 0;
  const restore = useOutlinerRestore({ ...params, ...restoreParams }, restoreEnabled);
  return { restore, enabled: restoreEnabled, restoring: restoreEnabled && restore.isPending };
}
