/** The print requests this account handles: the open count, the list and each decision. */
import {
  infiniteQueryOptions,
  queryOptions,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import {
  acceptPrintRequest,
  declinePrintRequest,
  getPrintRequest,
  linkPrintRequestJobs,
  listPrintRequests,
  markPrintRequestReady,
} from "@/lib/api/sharing";
import { PRINT_REQUEST_POLL_MS, PRINT_REQUESTS_KEY } from "@/lib/queries/print-request-summary";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import type { PrintRequestRead, PrintRequestStatus } from "@/types/sharing";

function detailKey(id: number | null) {
  return [...PRINT_REQUESTS_KEY, "detail", id] as const;
}

export function printRequestsOptions(status: PrintRequestStatus | null) {
  return infiniteQueryOptions({
    queryKey: [...PRINT_REQUESTS_KEY, "list", status],
    initialPageParam: undefined,
    queryFn: ({ signal, pageParam }: { signal: AbortSignal; pageParam: number | undefined }) =>
      listPrintRequests({ status, beforeId: pageParam }, { signal }),
    getNextPageParam: (page) => page.next_before_id,
    refetchInterval: PRINT_REQUEST_POLL_MS,
  });
}

export function printRequestOptions(id: number | null) {
  return queryOptions({
    queryKey: detailKey(id),
    queryFn: ({ signal }) => {
      if (id === null) throw new Error("Print request id is required");
      return getPrintRequest(id, { signal });
    },
    enabled: id !== null,
    refetchInterval: PRINT_REQUEST_POLL_MS,
  });
}

export function usePrintRequestDecisions() {
  const client = useQueryClient();
  function command<Input extends { id: number }>(run: (input: Input) => Promise<PrintRequestRead>) {
    return {
      mutationFn: async (input: Input) => {
        const session = getSessionVersion();
        const request = await run(input);
        requireSessionVersion(session);
        client.setQueryData(detailKey(request.id), request);
        return request;
      },
      onSettled: () => client.invalidateQueries({ queryKey: PRINT_REQUESTS_KEY }),
    };
  }
  return {
    accept: useMutation(command(({ id }: { id: number }) => acceptPrintRequest(id))),
    decline: useMutation(
      command(({ id, message }: { id: number; message: string | null }) =>
        declinePrintRequest(id, message),
      ),
    ),
    ready: useMutation(command(({ id }: { id: number }) => markPrintRequestReady(id))),
    linkJobs: useMutation(
      command(({ id, jobIds }: { id: number; jobIds: number[] }) =>
        linkPrintRequestJobs(id, jobIds),
      ),
    ),
  };
}
