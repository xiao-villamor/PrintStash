import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";

import {
  allowDispatch,
  getDispatchGrant,
  withdrawDispatch,
  type DispatchGrant,
} from "@/lib/api/dispatch-grant";
import { queryKeys } from "@/lib/query-client";

const grantKey = (printer: number) => ["printers", printer, "dispatch-grant"] as const;

export function dispatchGrantOptions(printer: number) {
  return queryOptions({
    queryKey: grantKey(printer),
    queryFn: ({ signal }) => getDispatchGrant(printer, signal),
    staleTime: 0,
  });
}

/** Permission changes what the printer can do, so every view of the printers reads it again. */
export function useDispatchGrantCommands(printer: number) {
  const client = useQueryClient();
  const accept = (grant: DispatchGrant) => {
    client.setQueryData(grantKey(printer), grant);
    for (const queryKey of [queryKeys.printers, queryKeys.fleetQueue, queryKeys.fleetSummary])
      void client.invalidateQueries({ queryKey });
  };
  return {
    allow: useMutation({
      mutationFn: (address: string) => allowDispatch(printer, address),
      onSuccess: accept,
    }),
    withdraw: useMutation({ mutationFn: () => withdrawDispatch(printer), onSuccess: accept }),
  };
}
