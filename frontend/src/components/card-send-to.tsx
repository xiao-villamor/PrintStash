import { lazy, Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { modelPrinterFilesOptions } from "@/features/library/model-detail";
import type { FileRead, ModelListItem } from "@/types";

const SendToButtons = lazy(() =>
  import("@/components/model-detail/send-to-buttons").then((module) => ({
    default: module.SendToButtons,
  })),
);

/** What a card asks to print; the plate and the printer only when it already chose them. */
export interface PrintTarget {
  model: ModelListItem;
  fileId: number;
  plate?: number | null;
  printerId?: number;
}

/** Mounted only while sending, so a card reads its printer files on demand. */
export function CardSendTo({
  target: { model, fileId, plate, printerId },
  revisions,
  onClose,
}: {
  target: PrintTarget;
  revisions: FileRead[];
  onClose: () => void;
}) {
  const printerFiles = useQuery(modelPrinterFilesOptions(model.id));
  return (
    <div className="hidden">
      <Suspense fallback={null}>
        <SendToButtons
          modelName={model.name}
          gcodeFiles={revisions}
          printerFiles={printerFiles.data ?? []}
          printerFilesUnavailable={
            printerFiles.isError
              ? {
                  error: printerFiles.error,
                  retry: () => void printerFiles.refetch(),
                  retrying: printerFiles.isFetching,
                }
              : undefined
          }
          open
          onOpenChange={(open) => !open && onClose()}
          preselectFileId={fileId}
          preselectPlate={plate}
          preselectPrinterId={printerId}
          compact
        />
      </Suspense>
    </div>
  );
}
