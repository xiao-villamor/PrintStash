/** The open count of the navigation, kept apart so every page loads only this read. */
import { useQuery } from "@tanstack/react-query";
import { getPrintRequestSummary } from "@/lib/api/print-request-summary";

export const PRINT_REQUESTS_KEY = ["print-requests"] as const;
export const PRINT_REQUEST_POLL_MS = 60_000;

/** Accounts without requests ask once; only those who receive them keep asking. */
export function usePrintRequestSummary(enabled: boolean) {
  return useQuery({
    queryKey: [...PRINT_REQUESTS_KEY, "summary"],
    queryFn: ({ signal }) => getPrintRequestSummary({ signal }),
    enabled,
    staleTime: PRINT_REQUEST_POLL_MS,
    refetchInterval: (query) => (query.state.data?.visible ? PRINT_REQUEST_POLL_MS : false),
  });
}
