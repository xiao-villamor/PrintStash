import { lazy, Suspense, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { modelPrinterFilesOptions, useModelPrintJobs } from "@/features/library/model-detail";
import { useAuth } from "@/lib/auth-context";
import { downloadAuthenticatedFile } from "@/lib/api";
import { uiText } from "@/lib/locale";
import { formatCalendarDate } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { toast } from "@/lib/toast";
import type {
  FileRead,
  FileRevisionStatus,
  ModelListItem,
  ModelPrintJobRead,
  ModelRead,
} from "@/types";
import { Button } from "@/components/ui/button";
import { RevisionStatusBadge } from "@/components/revision-status-badge";
const SendToButtons = lazy(() =>
  import("@/components/model-detail/send-to-buttons").then((module) => ({
    default: module.SendToButtons,
  })),
);
import { cardRevisions } from "@/features/library/card-detail";
import type { ReactNode, Ref } from "react";

function outcomes(jobs: ModelPrintJobRead[], file: FileRead) {
  const groups = new Map<
    string,
    { state: ModelPrintJobRead["state"]; printer: string; count: number }
  >();
  for (const job of jobs) {
    if (job.file_id !== file.id) continue;
    const key = JSON.stringify([job.state, job.printer_name]);
    const group = groups.get(key);
    if (group) group.count += 1;
    else groups.set(key, { state: job.state, printer: job.printer_name, count: 1 });
  }
  return [...groups.values()];
}

type ModelCardRevisionProps = {
  model: ModelListItem;
  detail?: ModelRead;
  summaryRef?: Ref<HTMLDivElement>;
  admitted: boolean;
  /** The recommended revision's status; absent when no status is known. */
  status: FileRevisionStatus | null | undefined;
  statusLabel: string | null | undefined;
  /** Bounding box from the list row, e.g. `166 × 166 × 1 mm`. */
  dimensions: string | null;
  /** Shown when the view spans folders; otherwise the card shows its file count. */
  collectionLabel?: string | null;
  children: ReactNode;
};

export function ModelCardRevision(props: ModelCardRevisionProps) {
  const revisions = cardRevisions(props.detail);
  const file = revisions.find((revision) => revision.is_recommended) ?? revisions[0];
  // The list row says whether any G-code exists, so the card takes its final
  // footer at once instead of swapping it when the detail arrives; a Model
  // without G-code never reads its detail at all. Most cards in a grid have
  // no G-code and mount as the grid scrolls, so they skip the revision's
  // print history and actions entirely.
  const showsRevision = props.detail ? Boolean(file) : props.model.gcode_file_count > 0;
  if (!showsRevision) {
    return (
      <CardContextFooter
        model={props.model}
        summaryRef={props.summaryRef}
        dimensions={props.dimensions}
        collectionLabel={props.collectionLabel}
      />
    );
  }
  return (
    <CardRevisionFooter
      {...props}
      revisions={revisions}
      file={file}
      status={file?.revision_status ?? props.status}
      statusLabel={file?.revision_label ?? props.statusLabel}
    />
  );
}

export function CardContextFooter({
  model,
  summaryRef,
  dimensions,
  collectionLabel,
}: Pick<ModelCardRevisionProps, "model" | "dimensions" | "collectionLabel" | "summaryRef">) {
  useUiLocale();
  return (
    <div ref={summaryRef} className="library-card-summary-container">
      <div className="library-card-revision-summary">
        <span className="sr-only">{uiText("No G-code yet")}</span>
        <p className="library-card-context" title={collectionLabel ?? undefined}>
          {collectionLabel
            ? collectionLabel.slice(collectionLabel.lastIndexOf("/") + 1)
            : uiText("counts.files", { count: model.file_count })}
        </p>
        {/* Every card ends on the same quiet line, so footers align across a row. */}
        <p className="library-card-meta">
          <span>{dimensions ?? ""}</span>
          <time dateTime={model.updated_at}>{formatCalendarDate(model.updated_at)}</time>
        </p>
      </div>
    </div>
  );
}

function CardRevisionFooter({
  model,
  summaryRef,
  detail,
  admitted,
  status,
  statusLabel,
  revisions,
  file,
  children,
}: ModelCardRevisionProps & { revisions: FileRead[]; file: FileRead | undefined }) {
  useUiLocale();
  const { user } = useAuth();
  const administrator = !!user?.is_superuser;
  const history = useModelPrintJobs(model.id, admitted && !!file && administrator);
  const [sendOpen, setSendOpen] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const canPrint =
    administrator && (detail?.effective_role === "edit" || detail?.effective_role === "admin");
  const results = file && history.data ? outcomes(history.data, file) : null;
  const outcomeLabels = results?.map(({ state, printer, count }) => ({
    state,
    printer,
    label: uiText("library.cardOutcome", {
      result:
        state === "completed"
          ? uiText("OK")
          : state === "failed"
            ? uiText("Failed")
            : state === "cancelled"
              ? uiText("Cancelled")
              : uiText("In progress"),
      count,
      printer,
    }),
  }));
  const resultText =
    outcomeLabels === undefined
      ? uiText("Print results not available")
      : outcomeLabels.length === 0
        ? uiText("Not printed yet")
        : outcomeLabels.map(({ label }) => label).join(" · ");
  const revision = file
    ? uiText("Rev {value1}", { value1: String(file.gcode_revision_number ?? file.version) })
    : uiText("Revision");

  async function download() {
    if (!file || downloading) return;
    setDownloading(true);
    try {
      await downloadAuthenticatedFile(`/api/v1/files/${file.id}/download`, file.original_filename);
    } catch (error) {
      toast.error(error);
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div ref={summaryRef} className="library-card-summary-container">
      <div className="library-card-revision-summary">
        <div className="library-card-revision-line" title={resultText}>
          {status && <RevisionStatusBadge status={status} label={statusLabel} />}
          <strong title={file?.revision_label ?? model.recommended_revision_label ?? undefined}>
            {revision}
          </strong>
          <div className="library-card-revision-actions">
            {file?.is_recommended && (
              <Button
                variant="ghost"
                size="icon-sm"
                disabled={!canPrint}
                onClick={() => setSendOpen(true)}
                aria-label={`${uiText("Print")} ${revision}`}
                title={canPrint ? uiText("Print") : uiText("Access restricted")}
                className="library-card-send"
              >
                <Printer3D aria-hidden />
              </Button>
            )}
            {file && (
              <Button
                variant="ghost"
                size="icon-sm"
                disabled={downloading}
                onClick={() => void download()}
                aria-label={`${uiText("Download")} ${revision}`}
                title={uiText("Download")}
              >
                <Download aria-hidden />
              </Button>
            )}
          </div>
        </div>
        <div className="library-card-data-row">
          {children}
          <time dateTime={model.updated_at}>{formatCalendarDate(model.updated_at)}</time>
        </div>
      </div>
      {sendOpen && canPrint && file && (
        <CardSendTo model={model} revisions={revisions} file={file} onOpenChange={setSendOpen} />
      )}
    </div>
  );
}

/** Mounted only while sending, so a card reads its printer files on demand. */
function CardSendTo({
  model,
  revisions,
  file,
  onOpenChange,
}: {
  model: ModelListItem;
  revisions: FileRead[];
  file: FileRead;
  onOpenChange: (open: boolean) => void;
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
          onOpenChange={onOpenChange}
          preselectFileId={file.id}
          compact
        />
      </Suspense>
    </div>
  );
}
