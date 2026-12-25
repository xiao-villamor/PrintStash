import { useRef, useState } from "react";
import {
  useLibraryReadingPosition,
  type LibraryReadingRenderer,
} from "@/features/library/reading-position";
import { useStartupThumbnails } from "@/lib/use-startup-thumbnails";
import { readVaultPreference, type LibraryAddress } from "./use-library-address";
import type { LibraryFolders } from "./use-library-folders";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryResult } from "./use-library-result";

const NO_LIST_SCROLL = { current: null };

export type LibrarySurface = ReturnType<typeof useLibrarySurface>;

/** The scrolling area: its element, its virtual lists and the reader's place in it. */
export function useLibrarySurface(
  address: LibraryAddress,
  pages: LibraryPages,
  folders: LibraryFolders,
  result: LibraryResult,
) {
  const content = useRef<HTMLElement>(null);
  const renderers = useRef(new Map<string, LibraryReadingRenderer>());
  const [compact] = useState(() => readVaultPreference("ps-vault-density") === "compact");
  const { snapshot, ready, refreshing, authority } = result;
  const { query } = pages;
  const reading = useLibraryReadingPosition(
    snapshot?.entry,
    "grid",
    content,
    NO_LIST_SCROLL,
    snapshot !== null && address.section === "models" && !authority.authorizationChanged,
    {
      ready,
      models: {
        count: snapshot?.modelPages ?? 0,
        more: query.hasNextPage ?? false,
        pending: query.isFetching,
        failed:
          query.isError &&
          !query.refreshRequired &&
          refreshing?.status !== "pending" &&
          refreshing?.status !== "stale",
        next: () => void query.loadMore(),
      },
      folders: {
        count: snapshot?.folderPages ?? 0,
        more: folders.hidden ? false : (folders.pages.hasNextPage ?? false),
        pending: folders.pages.isFetching,
        failed: folders.pages.isError,
        next: () => void folders.pages.fetchNextPage({ cancelRefetch: false }),
      },
    },
    renderers,
  );
  useStartupThumbnails(content, ready, result.listing.items.length > 0);
  return { content, renderers, reading, compact };
}
