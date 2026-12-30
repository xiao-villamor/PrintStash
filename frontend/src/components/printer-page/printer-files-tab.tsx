import { Suspense } from "react";

import { PrinterFiles } from "@/components/printer-file-history";
import { CardFolders } from "@/features/printers/bambu";
import { uiText } from "@/lib/locale";
import type { PrinterFileRead, PrinterRead } from "@/types";
import type { PrinterFileInventory } from "./use-printer-file-inventory";
import type { PrinterFileStart } from "./use-printer-file-start";

/** What is stored on the printer, and what may be done with it. */
export function PrinterFilesTab({
  printer,
  files,
  activeFilename,
  authBlockReason,
  inventory: { sync, syncing, deletion },
  deletionBlockReason,
  fileStart,
  onOpenJobs,
}: {
  printer: PrinterRead;
  files: PrinterFileRead[];
  activeFilename: string | undefined;
  authBlockReason: string | null;
  inventory: PrinterFileInventory;
  deletionBlockReason: string | null;
  fileStart: PrinterFileStart;
  onOpenJobs: () => void;
}) {
  const bambu = printer.provider === "bambu_lan";
  const unreachable = printer.last_error && printer.status === "offline";
  const inventoryView = (
    <PrinterFiles
      printer={printer}
      files={files}
      activeFilename={activeFilename}
      authBlockReason={authBlockReason}
      startBlockReason={fileStart.blockReason}
      deletionBlockReason={deletionBlockReason}
      startingId={fileStart.startingId}
      deletingId={deletion.deletingId}
      syncing={syncing}
      onSync={sync}
      onStart={fileStart.start}
      onDelete={deletion.ask}
      onOpenJobs={onOpenJobs}
      notes={
        unreachable && (
          <div className="printer-explorer-provider-notes">
            <p className="text-sm text-destructive">
              {uiText(
                "Could not connect to the printer. Check its address and network connection, then retry.",
              )}
            </p>
          </div>
        )
      }
    />
  );
  if (!bambu || !printer.access.can_admin) return inventoryView;
  return (
    <div className="space-y-4">
      {inventoryView}
      <Suspense fallback={null}>
        <CardFolders printerId={printer.id} deletionBlockReason={deletionBlockReason} />
      </Suspense>
    </div>
  );
}
