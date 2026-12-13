import { useQuery } from "@tanstack/react-query";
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
