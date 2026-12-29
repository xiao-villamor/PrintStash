import { useEffect } from "react";
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  dismissDiscoveredPrinter,
  readPrinterDiscovery,
  saveDiscoverySettings,
  startPrinterDiscovery,
  type DiscoveryScan,
  type DiscoverySettings,
  type PrinterDiscovery,
} from "@/lib/api/printer-discovery";
import { useAuth } from "@/lib/auth-context";
import { subscribeEvents } from "@/lib/events";
import { withSessionRequest } from "@/lib/session-transport";

const SEARCHING_REFRESH_MS = 2_000;

export const discoveryKey = ["printer-discovery"] as const;

function discoveryOptions() {
  return queryOptions({
    queryKey: discoveryKey,
    queryFn: ({ signal }) =>
      withSessionRequest((request) => readPrinterDiscovery({ signal: request.signal }), signal),
    staleTime: 30_000,
    refetchInterval: ({ state }) => (state.data?.active_job_id ? SEARCHING_REFRESH_MS : false),
  });
}

/** What was found nearby. Only an administrator may add printers, so only they read it. */
export function usePrinterDiscovery() {
  return useQuery({ ...discoveryOptions(), enabled: Boolean(useAuth().user?.is_superuser) });
}

/** The same read, refreshed as each search starts and ends. */
export function useLivePrinterDiscovery() {
  const enabled = Boolean(useAuth().user?.is_superuser);
  const client = useQueryClient();
  const query = usePrinterDiscovery();
  useEffect(() => {
    if (!enabled) return;
    return subscribeEvents((notice) => {
      if (
        notice.type === "resync" ||
        (notice.type === "job" && notice.kind === "printing.discover")
      )
        void client.invalidateQueries({ queryKey: discoveryKey, exact: true });
    });
  }, [client, enabled]);
  return query;
}

function useDiscoveryCommand<Input, Output>(
  send: (input: Input) => Promise<Output>,
  apply?: (current: PrinterDiscovery, answer: Output) => PrinterDiscovery,
) {
  const client = useQueryClient();
  return useMutation({
    retry: false,
    mutationFn: (input: Input) =>
      withSessionRequest(async (request) => {
        const answer = await send(input);
        request.assertCurrent();
        await client.cancelQueries({ queryKey: discoveryKey, exact: true });
        request.assertCurrent();
        client.setQueryData<PrinterDiscovery>(
          discoveryKey,
          (current) => current && (apply?.(current, answer) ?? current),
        );
        void client.invalidateQueries({ queryKey: discoveryKey, exact: true });
        return answer;
      }),
  });
}

export function useStartDiscovery() {
  return useDiscoveryCommand(
    (scan: DiscoveryScan) => startPrinterDiscovery(scan),
    (current, { job_id }) => ({ ...current, active_job_id: job_id }),
  );
}

export function useDismissDiscovered() {
  return useDiscoveryCommand(
    ({ id, dismissed }: { id: number; dismissed: boolean }) =>
      dismissDiscoveredPrinter(id, dismissed),
    (current, saved) => ({
      ...current,
      printers: current.printers.map((printer) => (printer.id === saved.id ? saved : printer)),
    }),
  );
}

export function useSaveDiscoverySettings() {
  return useDiscoveryCommand(
    (settings: DiscoverySettings) => saveDiscoverySettings(settings),
    (current, settings) => ({ ...current, settings }),
  );
}
