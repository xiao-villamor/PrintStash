import { useQueries, useQuery } from "@tanstack/react-query";
import { readCostLot } from "@/lib/api/cost-lots";
import { createContext, useContext } from "react";
import { ApiError } from "@/lib/errors";

interface ReportAccess {
  key: readonly ["cost-reports", string];
  onDenied: () => void;
  assertAllowed: () => void;
}

export const ReportAccessContext = createContext<ReportAccess | null>(null);

export function useReportAccess() {
  const access = useContext(ReportAccessContext);
  if (!access) throw new Error("Missing cost report scope");
  return access;
}

export async function authorized<T>(
  access: ReportAccess,
  signal: AbortSignal,
  read: (signal: AbortSignal) => Promise<T>,
) {
  try {
    access.assertAllowed();
    const result = await read(signal);
    access.assertAllowed();
    return result;
  } catch (error) {
    if (
      !signal.aborted &&
      error instanceof ApiError &&
      (error.status === 401 || error.status === 403)
    ) {
      access.onDenied();
    }
    throw error;
  }
}

export function useReportRead<T>(
  key: readonly unknown[],
  read: (signal: AbortSignal) => Promise<T>,
) {
  const access = useReportAccess();
  return useQuery({
    queryKey: [...access.key, ...key],
    queryFn: ({ signal }) => authorized(access, signal, read),
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
}

/**
 * The current state of the report's lots, one read each: their names and the
 * pieces still free to ship today. The report itself stays the frozen cut;
 * these are live readings set beside it.
 */
export function useReportLots(ids: readonly number[]) {
  const access = useReportAccess();
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: [...access.key, "lot", id],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        authorized(access, signal, (inner) => readCostLot(id, inner)),
      retry: false,
      staleTime: 0,
      gcTime: 0,
    })),
  });
}
