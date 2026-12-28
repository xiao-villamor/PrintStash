/** Manual material editing uses its existing observation timestamp contract. */
import { useEffect, useRef, useState } from "react";
import { queryOptions, skipToken, useQuery, useQueryClient } from "@tanstack/react-query";
import { checkFleetCompatibility } from "@/lib/api/fleet";
import { getPrinterMaterialState, updatePrinterManualMaterialState } from "@/lib/api/printers";
import { inspectSpoolmanOwnership } from "@/lib/api/spoolman";
import { isEarlierApiInstant } from "@/lib/format";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, withSessionRequest } from "@/lib/session-transport";
import type { ManualMaterialStateUpdate, PrinterMaterialStateRead } from "@/types";

export function printerMaterialsKey(id: number) {
  return ["printers", id, "material-state"] as const;
}

export function printerMaterialsOptions(id: number) {
  return queryOptions({
    queryKey: printerMaterialsKey(id),
    queryFn: ({ signal }) => getPrinterMaterialState(id, { signal }),
    retry: false,
  });
}

/** The report carries the filaments a revision, or one of its plates, declares. */
export function fleetCompatibilityOptions(
  fileId: number | null,
  printerId: number | null,
  plateIndex: number | null,
  read = checkFleetCompatibility,
) {
  return queryOptions({
    queryKey: ["fleet", "compatibility", fileId, printerId, plateIndex] as const,
    queryFn:
      fileId === null || printerId === null
        ? skipToken
        : () =>
            plateIndex === null ? read(fileId, [printerId]) : read(fileId, [printerId], plateIndex),
    retry: false,
  });
}

export function usePrinterMaterials(id: number) {
  const client = useQueryClient();
  const options = printerMaterialsOptions(id);
  const [session] = useState(getSessionVersion);
  const [retired, setRetired] = useState(false);
  const live = useRef(true);
  const command = useRef<AbortController | null>(null);
  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => {
      command.current?.abort();
      setRetired(true);
    });
    return () => {
      live.current = false;
      command.current?.abort();
      release();
    };
  }, []);
  const current = () => live.current && session === getSessionVersion();
  const query = useQuery({ ...options, enabled: !retired });
  async function save(payload: ManualMaterialStateUpdate) {
    if (!current()) throw new DOMException("Material editor was retired", "AbortError");
    if (command.current) throw new Error("A material save is already pending");
    const controller = new AbortController();
    command.current = controller;
    try {
      return await withSessionRequest(async (request) => {
        await client.cancelQueries({ queryKey: options.queryKey, exact: true });
        request.assertCurrent();
        const receipt = await updatePrinterManualMaterialState(id, payload, {
          signal: request.signal,
        });
        request.assertCurrent();
        await client.cancelQueries({ queryKey: options.queryKey, exact: true });
        request.assertCurrent();
        client.setQueryData<PrinterMaterialStateRead>(options.queryKey, (previous) =>
          previous?.updated_at &&
          receipt.updated_at &&
          isEarlierApiInstant(receipt.updated_at, previous.updated_at)
            ? previous
            : receipt,
        );
        return receipt;
      }, controller.signal);
    } finally {
      if (command.current === controller) command.current = null;
    }
  }
  return { query, save, current, retired };
}

export function useMachineSetup(printerId: number, enabled: boolean) {
  const { data, isPending, isError } = useQuery({
    ...printerMaterialsOptions(printerId),
    enabled,
  });
  const nozzle = data?.tools.find(
    (tool) => !tool.stale && tool.nozzle_diameter_mm !== null,
  )?.nozzle_diameter_mm;
  return { nozzle, slots: data?.slots ?? [], isPending, isError };
}

export function useSpoolmanOwnership(printerId: number, session: number) {
  return useQuery({
    queryKey: ["printers", printerId, "spoolman-ownership", session],
    queryFn: async ({ signal }) => {
      const observation = await inspectSpoolmanOwnership(printerId, { signal });
      if (observation.printer_id !== printerId) throw new Error("Unexpected ownership response");
      return observation;
    },
    enabled: false,
    retry: false,
  });
}
