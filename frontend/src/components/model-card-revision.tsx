import { useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";
import { useCardComposer } from "@/components/use-card-composer";
import { useAuth } from "@/lib/auth-context";
import { downloadAuthenticatedFile } from "@/lib/api";
import { uiText } from "@/lib/locale";
import { formatCalendarDate } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { toast } from "@/lib/toast";
import type { FileRevisionStatus, ModelListItem } from "@/types";
import type { CardRevision } from "@/types/library-browse";
import { Button } from "@/components/ui/button";
import { RevisionStatusBadge } from "@/components/revision-status-badge";
import type { ReactNode, Ref } from "react";

type ModelCardRevisionProps = {
  model: ModelListItem;
  shown: CardRevision | null | undefined;
  summaryRef?: Ref<HTMLDivElement>;
  onIntent?: (id: number | null) => void;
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
  const { shown, status, statusLabel, ...card } = props;
  const showsRevision = shown === undefined ? props.model.gcode_file_count > 0 : shown !== null;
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
      {...card}
      file={shown ?? undefined}
      status={shown ? shown.revision_status : (status ?? undefined)}
      statusLabel={shown?.revision_label ?? statusLabel}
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
  status,
  statusLabel,
  file,
  onIntent,
  children,
}: Omit<ModelCardRevisionProps, "shown"> & { file: CardRevision | undefined }) {
  useUiLocale();
  const { user } = useAuth();
  const administrator = !!user?.is_superuser;
  const composer = useCardComposer();
  const [downloading, setDownloading] = useState(false);
  const canPrint =
    administrator && (model.effective_role === "edit" || model.effective_role === "admin");
  const outcomeLabels = file?.outcomes?.map(({ state, printer_name: printer, count }) =>
    uiText("library.cardOutcome", {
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
  );
  const resultText =
    outcomeLabels === undefined
      ? uiText("Print results not available")
      : outcomeLabels.length === 0
        ? uiText("Not printed yet")
        : outcomeLabels.join(" · ");
  const revision = file
    ? uiText("Rev {value1}", { value1: String(file.revision_number) })
    : uiText("Revision");

  async function download() {
    if (!file || downloading) return;
    setDownloading(true);
    try {
      await downloadAuthenticatedFile(
        `/api/v1/files/${file.file_id}/download`,
        file.original_filename,
      );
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
          {status !== undefined && <RevisionStatusBadge status={status} label={statusLabel} />}
          <strong title={file?.revision_label ?? model.recommended_revision_label ?? undefined}>
            {revision}
          </strong>
          <div className="library-card-revision-actions">
            {file?.is_recommended && (
              <Button
                variant="ghost"
                size="icon-sm"
                disabled={!canPrint}
                aria-busy={composer.preparing || undefined}
                onPointerMove={() => canPrint && onIntent?.(model.id)}
                onFocus={() => canPrint && onIntent?.(model.id)}
                onPointerLeave={() => onIntent?.(null)}
                onBlur={() => onIntent?.(null)}
                onClick={() => void composer.prepare({ model, fileId: file.file_id })}
                aria-label={`${uiText("Print")} ${revision}`}
                title={canPrint ? uiText("Print") : uiText("Access restricted")}
                className="library-card-send"
              >
                {composer.preparing ? (
                  <Loader2 className="animate-spin" aria-hidden />
                ) : (
                  <Printer3D aria-hidden />
                )}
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
      {canPrint && composer.dialog}
    </div>
  );
}
