import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import {
  listEnergyConnections,
  readEnergyBinding,
  readEnergyProbe,
  readPrinterMeter,
  type ProbeAccepted,
} from "@/lib/api/energy";
import { parseApiInstant } from "@/lib/format";

export const energyKeys = {
  connections: (scope: string) => ["energy", scope, "connections"] as const,
  binding: (scope: string, printer: number) => ["energy", scope, "binding", printer] as const,
  meter: (scope: string, printer: number) => ["energy", scope, "meter", printer] as const,
};

const pollingRead = { staleTime: 0, gcTime: 0, retry: false, refetchInterval: 15_000 };

const firstPage: number | null = null;

export function energyConnectionsOptions(scope: string) {
  return infiniteQueryOptions({
    ...pollingRead,
    queryKey: energyKeys.connections(scope),
    initialPageParam: firstPage,
    queryFn: ({ pageParam, signal }: { pageParam: number | null; signal: AbortSignal }) =>
      listEnergyConnections(pageParam, signal),
    getNextPageParam: (last): number | null => last.next_cursor,
  });
}

export function energyBindingOptions(scope: string, printer: number) {
  return queryOptions({
    ...pollingRead,
    queryKey: energyKeys.binding(scope, printer),
    queryFn: ({ signal }) => readEnergyBinding(printer, signal),
  });
}

export function energyMeterOptions(scope: string, printer: number, hours: number) {
  const limit = 500;
  return queryOptions({
    ...pollingRead,
    queryKey: [...energyKeys.meter(scope, printer), hours, limit],
    queryFn: ({ signal }) => readPrinterMeter(printer, hours, limit, signal),
  });
}

export function probeExpired(probe: Pick<ProbeAccepted, "expires_at">): boolean {
  const deadline = parseApiInstant(probe.expires_at);
  return deadline === null || deadline.getTime() <= Date.now();
}

export function energyProbeOptions(scope: string, connection: number, probe: ProbeAccepted) {
  return queryOptions({
    queryKey: ["energy", scope, "probe", connection, probe.probe_id],
    queryFn: ({ signal }) => readEnergyProbe(connection, probe.probe_id, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: (query) =>
      !query.state.error &&
      !probeExpired(probe) &&
      (!query.state.data || query.state.data.health === "checking")
        ? 1000
        : false,
  });
}
