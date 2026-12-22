import { useState } from "react";

import { usePrinterFileMutation } from "@/features/printers/queries";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { UseRequireAuthReturn } from "@/lib/use-require-auth";
import type { PrinterFileRead } from "@/types";
import type { PrinterConnection } from "./use-printer-connection";

/** Re-read what is stored on the printer, or delete one of its files once confirmed. */
export function usePrinterFileInventory(
  printerId: number,
  auth: UseRequireAuthReturn,
  { beginRequest, clearError }: PrinterConnection,
) {
  const mutation = usePrinterFileMutation();
  const [syncing, setSyncing] = useState(false);
  const [target, setTarget] = useState<PrinterFileRead | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);

  async function sync() {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    const request = beginRequest();
    setSyncing(true);
    clearError();
    try {
      await mutation.mutateAsync({ kind: "sync", printerId, signal: request.signal });
      if (!request.isCurrent()) return;
      toast.success(uiText("Printer files synced"));
    } catch (e) {
      if (request.isCurrent()) toast.error(e);
    } finally {
      if (request.isCurrent()) setSyncing(false);
    }
  }

  async function confirmDelete() {
    if (!target) return;
    const request = beginRequest();
    setDeletingId(target.id);
    clearError();
    try {
      await mutation.mutateAsync({
        kind: "delete",
        printerId,
        fileId: target.id,
        signal: request.signal,
      });
      if (!request.isCurrent()) return;
      toast.success(uiText("Printer file deleted"));
    } catch (e) {
      if (request.isCurrent()) toast.error(e);
    } finally {
      if (request.isCurrent()) {
        setDeletingId(null);
        setTarget(null);
      }
    }
  }

  return {
    sync,
    syncing,
    deletion: {
      target,
      deletingId,
      ask: (file: PrinterFileRead) => {
        if (auth.isAuthenticated) setTarget(file);
        else auth.showAuthRequiredToast();
      },
      dismiss: () => {
        if (deletingId === null) setTarget(null);
      },
      confirm: confirmDelete,
    },
  };
}

export type PrinterFileInventory = ReturnType<typeof usePrinterFileInventory>;
