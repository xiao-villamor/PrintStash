import { skipToken, useQuery, type QueryClient } from "@tanstack/react-query";

import { ApiError } from "@/lib/errors";
import { listCameras, listFleetCameraPrinters } from "@/lib/api/printer-cameras";

export const cameraKeys = {
  catalog: (printer: number | null) => ["printer-cameras", printer] as const,
  fleet: ["printer-cameras", "fleet"] as const,
  grants: (printer: number) => ["printer-camera-grants", printer] as const,
  advertised: (printer: number) => ["advertised-cameras", printer] as const,
};

export function cameraAccessDenied(error: Error | null) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

export function useCameraCatalog(printer: number | null, enabled = true) {
  return useQuery({
    queryKey: cameraKeys.catalog(printer),
    queryFn: printer === null ? skipToken : ({ signal }) => listCameras(printer, signal),
    enabled: enabled && printer !== null,
    retry: (count, error) => !cameraAccessDenied(error) && count < 1,
  });
}

export function useFleetCameraPrinters(enabled: boolean) {
  return useQuery({
    queryKey: cameraKeys.fleet,
    queryFn: ({ signal }) => listFleetCameraPrinters(signal),
    enabled,
    refetchInterval: 30_000,
  });
}

export async function refreshCameras(client: QueryClient, printer: number) {
  await Promise.all([
    client.invalidateQueries({ queryKey: cameraKeys.catalog(printer) }),
    client.invalidateQueries({ queryKey: cameraKeys.fleet }),
  ]);
}
