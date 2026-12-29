import { useQuery } from "@tanstack/react-query";

import { SendToButtons } from "@/components/model-detail/send-to-buttons";
import { cardRevisions } from "@/features/library/card-detail";
import { modelDetailOptions, modelPrinterFilesOptions } from "@/features/library/model-detail";
import { uiText } from "@/lib/locale";
import { usePrintRequestDecisions } from "@/lib/queries/print-requests";
import { toast } from "@/lib/toast";
import type { PrintRequestRead } from "@/types/sharing";

/** Prepare print for a request: its copies are filled in and the jobs made here answer it. */
export function PreparePrintRequest({
  request,
  onClose,
}: {
  request: PrintRequestRead;
  onClose: () => void;
}) {
  const { linkJobs } = usePrintRequestDecisions();
  if (request.model_id === null) throw new Error("A request without its Model cannot be prepared");
  const model = useQuery(modelDetailOptions(request.model_id));
  const printerFiles = useQuery(modelPrinterFilesOptions(request.model_id));
  if (!model.data) return null;
  return (
    <div className="hidden">
      <SendToButtons
        modelName={request.model_name}
        gcodeFiles={cardRevisions(model.data)}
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
        initialDeliveryMode="queue"
        initialCopies={request.quantity}
        dialogTitle={uiText("modelDetail.preparePrint")}
        onJobs={(jobIds) =>
          linkJobs.mutate({ id: request.id, jobIds }, { onError: (error) => toast.error(error) })
        }
        onDelivered={(_, message) => toast.success(message)}
        compact
      />
    </div>
  );
}
