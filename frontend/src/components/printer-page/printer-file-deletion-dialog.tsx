import { ConfirmModal } from "@/components/ui/confirm-modal";
import { uiText } from "@/lib/locale";
import type { PrinterFileInventory } from "./use-printer-file-inventory";

/** A file deleted off the machine cannot be brought back from here, so it asks by name. */
export function PrinterFileDeletionDialog({
  printerName,
  deletion: { target, deletingId, dismiss, confirm },
  blockReason,
}: {
  printerName: string;
  deletion: PrinterFileInventory["deletion"];
  blockReason: string | null;
}) {
  return (
    <ConfirmModal
      open={!!target}
      onClose={dismiss}
      onConfirm={confirm}
      busy={deletingId !== null}
      confirmDisabled={blockReason !== null}
      title={uiText("Delete printer file?")}
      description={
        target
          ? uiText("{value1} will be deleted from {value2}.", {
              value1: String(target.remote_filename),
              value2: String(printerName),
            })
          : uiText("This file will be deleted from the printer.")
      }
    >
      {blockReason && <p className="text-sm text-warning">{blockReason}</p>}
    </ConfirmModal>
  );
}
