import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";

import type { PrinterDiscovery } from "@/lib/api/printer-discovery";
import { useAuth } from "@/lib/auth-context";
import { subscribeEvents } from "@/lib/events";

import { discoveryKey, usePrinterDiscovery, useStartDiscovery } from "./queries";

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

/** Listens once for printers that announce themselves, when PrintStash can hear them. */
export function useListenOnOpen(
  discovery: PrinterDiscovery | undefined,
  search: ReturnType<typeof useStartDiscovery>["mutate"],
): void {
  const listened = useRef(false);
  const hears = discovery?.network_mode === "local";
  const searching = Boolean(discovery?.active_job_id);
  useEffect(() => {
    if (!hears || listened.current) return;
    listened.current = true;
    if (!searching) search({ listen_only: true });
  }, [hears, search, searching]);
}
