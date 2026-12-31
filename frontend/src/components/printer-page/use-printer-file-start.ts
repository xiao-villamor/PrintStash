import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { useProjectFeeds } from "@/components/project-feed-picker";
import { startBlockedBy } from "@/components/print-start";
import { useStartOptions } from "@/features/printers/bambu/use-start-options";
import { usePrinterFileMutation } from "@/features/printers/queries";
import { uiText } from "@/lib/locale";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { toast } from "@/lib/toast";
import type { UseRequireAuthReturn } from "@/lib/use-require-auth";
import type { PrinterFileRead, PrinterRead } from "@/types";
import type { FeedSelection, StartOptions } from "@/types/printers";
import type { PrinterConnection } from "./use-printer-connection";
import { unknownStateReason, type PrinterTelemetry } from "./use-printer-telemetry";

/** Start a file that is already on the printer, asking for its feeds when it has plates. */
export function usePrinterFileStart({
  printerId,
  printer,
  telemetry,
  bedHeld,
  auth,
  connection: { beginRequest, clearError },
  onStarted,
}: {
  printerId: number;
  printer: PrinterRead | null;
  telemetry: PrinterTelemetry;
  bedHeld: boolean;
  auth: UseRequireAuthReturn;
  connection: PrinterConnection;
  onStarted: () => void;
}) {
  const mutation = usePrinterFileMutation();
  const [target, setTarget] = useState<PrinterFileRead | null>(null);
  const plates = useQuery(gcodePlatesOptions(target?.file_id ?? null));
  const feeds = useProjectFeeds(
    String(target?.id ?? ""),
    target && printer ? [printer] : [],
    target?.plate_index == null
      ? []
      : (plates.data?.filaments_by_plate?.[target.plate_index] ?? []),
  );
  const startOptions = useStartOptions(
    String(target?.id ?? ""),
    target && printer ? [printer] : [],
  );
  const [startingId, setStartingId] = useState<number | null>(null);

  async function send(
    file: PrinterFileRead,
    feedAssignment?: FeedSelection[],
    options?: StartOptions,
  ) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    const request = beginRequest();
    setStartingId(file.id);
    clearError();
    try {
      const job = await mutation.mutateAsync({
        kind: "start",
        printerId,
        signal: request.signal,
        payload: {
          remote_filename: file.remote_filename,
          file_id: file.file_id,
          feed_assignment: feedAssignment?.length ? feedAssignment : undefined,
          start_options: options,
        },
      });
      if (!request.isCurrent() || !job) return;
      toast.success(uiText("Print started (job #{value1})", { value1: String(job.id) }));
      onStarted();
      setTarget(null);
    } catch (e) {
      if (request.isCurrent()) toast.error(e);
    } finally {
      if (request.isCurrent()) setStartingId(null);
    }
  }

  function start(file: PrinterFileRead) {
    const choosesFeeds =
      printer?.provider === "bambu_lan" &&
      file.plate_index != null &&
      file.remote_filename.toLowerCase().endsWith(".3mf");
    if (choosesFeeds) setTarget(file);
    else void send(file);
  }

  return {
    start,
    blockReason:
      printer &&
      (unknownStateReason(telemetry.state) ??
        startBlockedBy(printer, telemetry.snapshot) ??
        (bedHeld ? uiText("printer.releaseBedBeforeStart") : null)),
    startingId,
    target,
    plates,
    feeds,
    startOptions,
    dismiss: () => setTarget(null),
    confirm: () => {
      if (target) void send(target, feeds.assignments[printerId], startOptions.of(printerId));
    },
  };
}

export type PrinterFileStart = ReturnType<typeof usePrinterFileStart>;
