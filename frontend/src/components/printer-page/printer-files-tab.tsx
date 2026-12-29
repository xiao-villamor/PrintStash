import { Suspense } from "react";

import { PrinterFiles } from "@/components/printer-file-history";
import { CardFolders } from "@/features/printers/bambu";
import { knownUiText, uiText } from "@/lib/locale";
import type { PrinterFileRead, PrinterRead } from "@/types";
import type { PrinterFileInventory } from "./use-printer-file-inventory";
import type { PrinterFileStart } from "./use-printer-file-start";

function PrinterProviderNotes({ printer }: { printer: PrinterRead }) {
  if (!printer.capabilities.support_notes.length) return null;
  return (
    <section
      aria-label={uiText("Provider support")}
      className="space-y-1 border-l-2 border-border pl-3 text-xs text-muted-foreground"
    >
      {printer.capabilities.support_notes.map((note) => (
        <p key={note}>{knownUiText(note)}</p>
      ))}
    </section>
  );
}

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
        ((!bambu && printer.capabilities.support_notes.length > 0) || unreachable) && (
          <div className="printer-explorer-provider-notes">
            {!bambu && <PrinterProviderNotes printer={printer} />}
            {unreachable && (
              <p className="text-sm text-destructive">
                {uiText(
                  "Could not connect to the printer. Check its address and network connection, then retry.",
                )}
              </p>
            )}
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
