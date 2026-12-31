import { lazy, Suspense } from "react";
import { useSentFiles } from "@/components/model-detail/use-sent-files";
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
  const sentFiles = useSentFiles(model.id);
  return (
    <div className="hidden">
      <Suspense fallback={null}>
        <SendToButtons
          modelName={model.name}
          gcodeFiles={revisions}
          {...sentFiles}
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
