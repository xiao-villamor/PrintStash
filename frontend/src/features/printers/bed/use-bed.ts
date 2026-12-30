import { onlineManager, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";

import { FLEET_LIVE_REFRESH_MS, printerDetailOptions } from "@/features/printers/queries";
import { decideFleetOperatorGate } from "@/lib/api/fleet";
import { ApiError, parseApiError } from "@/lib/errors";
import { useFleetQueue, useFleetSummary } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { withSessionRequest } from "@/lib/session-transport";
import type { PrinterRead } from "@/types";
import { bedView, nextPrint, type BedView, type FleetRow, type NextPrint } from "./view";

const REFRESH = { refetchInterval: FLEET_LIVE_REFRESH_MS };

export type BedRead =
  | { status: "loading" }
  | { status: "gone" }
  | { status: "denied" }
  | { status: "unreachable"; retry: () => void }
  | { status: "ready"; printer: PrinterRead; row: FleetRow; bed: BedView; next: NextPrint };

function refusal(error: Error | null): "gone" | "denied" | null {
  if (!(error instanceof ApiError)) return null;
  if (error.status === 404) return "gone";
  return error.status === 403 ? "denied" : null;
}

/** One printer's bed, read again while the screen is open: another phone may answer first. */
export function useBed(printerId: number): BedRead {
  const online = useSyncExternalStore(
    (changed) => onlineManager.subscribe(changed),
    () => onlineManager.isOnline(),
  );
  const detail = useQuery({ ...printerDetailOptions(printerId), ...REFRESH, staleTime: 0 });
  const refused = refusal(detail.error);
  const reads = { ...REFRESH, enabled: refused === null };
  const queue = useFleetQueue({ ...reads, historyLimit: 0 });
  const summary = useFleetSummary(reads);
  if (refused) return { status: refused };
  if (!online || detail.isError || queue.isError || summary.isError)
    return {
      status: "unreachable",
      retry: () => void Promise.all([detail.refetch(), queue.refetch(), summary.refetch()]),
    };
  const row = summary.data?.printers.find(({ printer_id }) => printer_id === printerId);
  if (!detail.data || !queue.data || !row) return { status: "loading" };
  return {
    status: "ready",
    printer: detail.data,
    row,
    bed: bedView(row, queue.data),
    next: nextPrint(row, queue.data),
  };
}

/** Who cleared the bed: this phone, or somebody before it. */
export type Confirmation = "confirmed" | "answered";

const ANSWERED_BEFORE: ReadonlySet<string> = new Set([
  "operator_decision_not_pending",
  "queue_job_not_found",
]);

/**
 * Confirms the prints the person was shown, never one that ended since. A phone without
 * a connection fails at once, so no confirmation waits to be sent later.
 */
export function useBedConfirmation(bed: BedRead) {
  const client = useQueryClient();
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const command = useMutation({
    networkMode: "always",
    mutationFn: (prints: readonly number[]) =>
      withSessionRequest(async (request) => {
        let answer: Confirmation = "answered";
        for (const id of prints) {
          try {
            await decideFleetOperatorGate(id, "release");
            answer = "confirmed";
          } catch (cause) {
            if (!ANSWERED_BEFORE.has(parseApiError(cause).code)) throw cause;
          }
          request.assertCurrent();
        }
        return answer;
      }),
    onMutate: () => setConfirmation(null),
    onSuccess: setConfirmation,
    onSettled: () =>
      Promise.all(
        [queryKeys.fleetQueue, queryKeys.fleetSummary].map((queryKey) =>
          client.invalidateQueries({ queryKey }),
        ),
      ),
  });
  const waitsAgain = bed.status === "ready" && bed.bed.kind === "waiting" && !command.isPending;
  if (waitsAgain && confirmation === "confirmed") setConfirmation(null);
  return {
    confirmation,
    pending: command.isPending,
    error: command.error,
    confirm: (prints: readonly number[]) => command.mutate(prints),
  };
}
