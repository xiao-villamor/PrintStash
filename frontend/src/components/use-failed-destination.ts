import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";

import { getFailedDestination } from "@/lib/api/fleet";
import { parseApiError } from "@/lib/errors";

type FailureReader = { getFailedDestination: typeof getFailedDestination };

async function readableFailure(
  fileId: number,
  signal: AbortSignal,
  { getFailedDestination: read }: FailureReader,
) {
  try {
    return await read(fileId, signal);
  } catch (error) {
    if (parseApiError(error).status === 403) return null;
    throw error;
  }
}

/**
 * Where a file last failed, read again each time a dialog takes it up. Someone who may not
 * open the file has no failure to be told about. Until it is known, `problem` says why the
 * file cannot be sent yet. `stillStands` reads it once more and says whether the answer on
 * screen holds; only a different answer touches the draft. `known` names what the caller has seen of the file's
 * prints; a change there reads it again.
 */
export function useFailedDestination(
  fileId: number | null,
  reader: FailureReader = { getFailedDestination },
  known = "",
) {
  const client = useQueryClient();
  const queryKey = ["failed-destination", fileId, known];
  const answer = useQuery({
    queryKey,
    queryFn: fileId === null ? skipToken : ({ signal }) => readableFailure(fileId, signal, reader),
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  });
  return {
    failed: answer.data ?? null,
    problem: answer.isFetching
      ? ("Loading..." as const)
      : answer.isError
        ? ("queue.failureUnread" as const)
        : null,
    unread: answer.isError
      ? { error: answer.error, retry: () => void answer.refetch(), retrying: answer.isFetching }
      : null,
    async stillStands(): Promise<"yes" | "changed" | "unread"> {
      if (fileId === null) return "yes";
      try {
        const fresh = await readableFailure(fileId, new AbortController().signal, reader);
        if (JSON.stringify(fresh) === JSON.stringify(answer.data)) return "yes";
        client.setQueryData(queryKey, fresh);
        return "changed";
      } catch {
        void answer.refetch();
        return "unread";
      }
    },
  };
}

export type LastFailure = ReturnType<typeof useFailedDestination>;
