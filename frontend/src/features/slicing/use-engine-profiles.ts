import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { SlicingEngine } from "@/types/slicing";
import { engineDisplayLabel, installedEngine } from "./engine-preference";
import { catalogFailure, catalogOptions, enginesOptions, type CatalogFailure } from "./queries";

export function useEngineDiscovery(pinned: boolean) {
  const engines = useQuery(enginesOptions());
  const available = pinned || engines.isSuccess ? engines.data : undefined;
  return {
    installed: available?.enabled ? available.engines : [],
    unavailable: available?.enabled ? (available.unavailable ?? []) : [],
    loading: engines.isPending || (!pinned && engines.isFetching),
    error: engines.error,
    isFetching: engines.isFetching,
    refetch: engines.refetch,
  };
}

export type EngineDiscovery = ReturnType<typeof useEngineDiscovery>;

export function useEngineProfiles(
  discovery: EngineDiscovery,
  selected: SlicingEngine | undefined,
  mode: "active" | "switch" | "review",
) {
  const { installed, unavailable } = discovery;
  const current = selected && installedEngine(installed, selected);
  const offline =
    selected &&
    !installed.some((row) => row.id === selected.id) &&
    unavailable.some((row) => row.id === selected.id);
  const [disconnected, setDisconnected] = useState<SlicingEngine>();
  const reconnecting = current && disconnected === selected;
  const engineId = current?.id ?? (offline ? selected.id : null);
  const catalog = useQuery({
    ...catalogOptions(engineId),
    enabled: Boolean(current),
    retryOnMount: mode !== "review",
    ...((reconnecting || mode === "switch") && { staleTime: 0 }),
  });
  const client = useQueryClient();
  useEffect(() => {
    if (offline)
      void client.cancelQueries({ queryKey: catalogOptions(engineId).queryKey, exact: true });
  }, [client, engineId, offline]);
  const checking = Boolean(reconnecting && catalog.fetchStatus !== "idle");
  const pending = offline || checking ? selected : undefined;
  if (pending !== disconnected) setDisconnected(pending);
  const failure: CatalogFailure | null = pending
    ? {
        kind: "offline",
        error: discovery.error,
        name: engineDisplayLabel([...installed, ...unavailable], pending),
        retrying: discovery.isFetching || checking,
        onRetry: () => void discovery.refetch(),
      }
    : (catalogFailure(discovery) ?? catalogFailure(catalog));
  return { current, catalog, failure };
}
