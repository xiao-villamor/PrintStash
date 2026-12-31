import { lazy, Suspense } from "react";

import { PrintFailureCategoryControl } from "@/components/print-failure-category";
import { PrintJobCost } from "@/components/print-job-cost";
import { PrintJobReproducibility } from "@/components/print-job-reproducibility";
import { PrintJobSpools } from "@/components/print-job-spools";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { AttemptHistoryAction } from "@/features/printers/attempts";
import { useObservedText } from "@/features/printers/observed/text";
import { finishPhotoOf, PrintPhoto, PrintReviewControl } from "@/features/printers/outcomes";
import { formatCost, timeAgo } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { knownUiText, uiText } from "@/lib/locale";
import { printJobArtifactLabel } from "@/lib/print-job-reproducibility";
import { usePrinters } from "@/lib/queries";
import type { ModelPrintJobRead } from "@/types";

import { formatPlateEstimate } from "./format-plate-estimate";
import { jobInstant } from "./presentation";
import { noPrintNote, printJobErrorText, printTitle } from "./print-job-text";

const QueueAgain = lazy(() =>
  import("@/components/fleet-add-job").then((module) => ({
    default: module.FleetQueueAgainAction,
  })),
);

function printFacts(job: ModelPrintJobRead): string {
  return [
    job.source === "external"
      ? printJobArtifactLabel(job)
      : uiText("Rev {value1}", { value1: String(job.gcode_revision_number ?? "—") }),
    timeAgo(jobInstant(job)),
    job.material_type,
    job.actual_duration_s !== null &&
      formatPlateEstimate("estimated_time_s", job.actual_duration_s),
    job.filament_used_g !== null && formatPlateEstimate("filament_weight_g", job.filament_used_g),
    job.filament_cost !== null && !job.production_cost && formatCost(job.filament_cost),
    noPrintNote(job),
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Everything recorded about one print, and what can be done with it. */
export function PrintDetailDialog({
  open,
  onClose,
  job,
  modelId,
  onCategorySaved,
  onOpenRevision,
}: {
  open: boolean;
  onClose: () => void;
  job: ModelPrintJobRead;
  modelId: number;
  onCategorySaved: () => void;
  onOpenRevision?: () => void;
}) {
  useUiLocale();
  const observed = useObservedText();
  const printer = usePrinters().data?.find((candidate) => candidate.id === job.printer_id);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={printTitle(job)}
      description={printFacts(job)}
      footer={
        <>
          <AttemptHistoryAction jobId={job.id} />
          {onOpenRevision && (
            <Button
              size="xs"
              variant="outline"
              onClick={() => {
                onClose();
                onOpenRevision();
              }}
            >
              {uiText("modelDetail.viewRevision")}
            </Button>
          )}
          {printer && (
            <Suspense fallback={null}>
              <QueueAgain job={{ ...job, model_id: modelId }} printer={printer} />
            </Suspense>
          )}
        </>
      }
    >
      <div className="flex flex-col gap-4 text-sm wrap-anywhere">
        {job.error && (
          <p className="text-error">
            {printJobErrorText(job, job.error, observed)}{" "}
            {job.fault && <span className="font-mono text-xs">{job.fault.code}</span>}
          </p>
        )}
        <PrintPhoto
          photo={finishPhotoOf(job, job.printer_id, printJobArtifactLabel(job))}
          className="w-40"
        />
        <div className="self-start empty:hidden">
          <PrintReviewControl job={job} modelId={modelId} variant="compact" />
        </div>
        {job.is_print && job.failure_category && !job.review && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-muted-foreground">{uiText("Failure category")}</span>
            <PrintFailureCategoryControl
              jobId={job.id}
              category={job.failure_category}
              onSaved={onCategorySaved}
            />
          </div>
        )}
        {job.production_cost && <PrintJobCost cost={job.production_cost} />}
        <PrintJobSpools planned={job.planned_spools} reported={job.reported_spools} />
        {job.source === "external" && (
          <p className="text-xs font-medium text-muted-foreground">
            {knownUiText(job.artifact_evidence)}
          </p>
        )}
        <PrintJobReproducibility
          job={job}
          previewHref={`/models/${modelId}`}
          presentation="history"
        />
      </div>
    </Modal>
  );
}
