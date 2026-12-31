import { useSyncExternalStore } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { listSourceArchives } from "@/lib/api/source-archives";
import { onAuthChange } from "@/lib/auth-store";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { SourceArchive, SourceArchivePage } from "@/types";

export const sourceArchiveKeys = {
  all: ["source-archives"] as const,
  folder: (session: number, collectionId: number | null) =>
    ["source-archives", session, collectionId] as const,
};

/** The next offset to read, or undefined once every archive is loaded. */
export function nextArchiveOffset(pages: readonly SourceArchivePage[]): number | undefined {
  const last = pages.at(-1);
  if (last === undefined) return 0;
  const loaded = pages.reduce((count, page) => count + page.items.length, 0);
  return loaded < last.total && last.items.length > 0 ? loaded : undefined;
}

export interface FolderArchives {
  /** Loaded archives by name; null until the first page arrives. */
  archives: SourceArchive[] | null;
  total: number;
  hasMore: boolean;
  loadingMore: boolean;
  loadMore: () => void;
}

/** The archive files Library sources list in one folder (`null`: the root).
 *  A secondary read: it waits for the library's first usable frame. */
export function useFolderArchives(collectionId: number | null, enabled: boolean): FolderArchives {
  const startup = useLibraryStartup();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const query = useInfiniteQuery({
    queryKey: sourceArchiveKeys.folder(session, collectionId),
    enabled: enabled && startup.canLoad("source-archives"),
    initialPageParam: 0,
    queryFn: async ({ pageParam, signal }) => {
      requireSessionVersion(session);
      const page = await listSourceArchives(collectionId, pageParam, { signal });
      requireSessionVersion(session);
      return page;
    },
    getNextPageParam: (_last, pages) => nextArchiveOffset(pages),
  });
  const pages = query.data?.pages;
  return {
    archives: pages === undefined ? null : pages.flatMap((page) => page.items),
    total: pages === undefined ? 0 : (pages.at(-1)?.total ?? 0),
    hasMore: query.hasNextPage,
    loadingMore: query.isFetchingNextPage,
    loadMore: () => void query.fetchNextPage(),
  };
}
