import { skipToken, useQuery } from "@tanstack/react-query";

import { listTrashedArchiveEntries } from "@/lib/api/artifact-uploads";
import type { ArchiveReviewDraft } from "@/lib/task-center";

/**
 * The chosen pieces of a reviewed ZIP that are in the Trash. `undecided` holds the
 * import until the answer arrives and the person decides.
 *
 * A check that fails counts as none: the server still leaves in the Trash whatever
 * nobody agreed to restore.
 */
export function useTrashedPieces(
  session: number,
  archiveId: string | undefined,
  { selected, restoresTrashed = false }: ArchiveReviewDraft,
) {
  const query = useQuery({
    queryKey: ["archive-trashed-files", session, archiveId],
    queryFn:
      archiveId === undefined
        ? skipToken
        : ({ signal }) => listTrashedArchiveEntries(archiveId, signal),
    staleTime: 0,
    retry: false,
  });
  const pieces =
    query.data?.matches.filter(({ entry_name }) => selected.includes(entry_name)) ?? [];
  const names = new Set(pieces.map(({ entry_name }) => entry_name));
  return {
    pieces,
    others: selected.filter((name) => !names.has(name)),
    restore: pieces.map(({ entry_name, model_id }) => ({ entry_name, model_id })),
    undecided: (selected.length > 0 && query.isLoading) || (pieces.length > 0 && !restoresTrashed),
  };
}

export type TrashedPieces = ReturnType<typeof useTrashedPieces>;
