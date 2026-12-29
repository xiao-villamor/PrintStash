import { useState } from "react";

import { MultipartExportBed } from "@/components/multipart-export-bed";
import { MultipartExportParts } from "@/components/multipart-export-parts";
import { MultipartExportProgress } from "@/components/multipart-export-progress";
import { ReadFailure } from "@/components/read-failure";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import {
  initialChoices,
  layoutRequest,
  MAX_QUANTITY,
  startExport,
  useBedDraft,
  useExportOptions,
  useExportPlan,
  type DraftProblem,
  type PartChoices,
} from "@/features/library/multipart-export";
import { ApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText, type MessageKey } from "@/lib/locale";
import type { ExportOptionsRead, ExportPlanRead } from "@/types/multipart-exports";

const PROBLEMS = {
  no_parts: "multipart.export.chooseParts",
  quantity: "multipart.export.checkQuantity",
  bed: "multipart.export.enterBed",
} as const satisfies Record<DraftProblem, MessageKey>;

function PlanSummary({ plan }: { plan: ExportPlanRead }) {
  const { placed, left_out, unmeasured } = plan;
  const stayOut = left_out.reduce((sum, { quantity }) => sum + quantity, 0);
  return (
    <>
      {placed === 0 && unmeasured.length === 0 ? (
        <p className="font-medium">{uiText("multipart.export.nothingFits")}</p>
      ) : stayOut > 0 ? (
        <p className="font-medium text-warning">
          {uiText("multipart.export.staysOut", { count: stayOut })}
        </p>
      ) : (
        unmeasured.length === 0 && (
          <p className="font-medium">{uiText("multipart.export.fitsAll")}</p>
        )
      )}
      {unmeasured.length > 0 && (
        <p className="text-muted-foreground">
          {uiText("multipart.export.unmeasured", { count: unmeasured.length })}
        </p>
      )}
    </>
  );
}

function UnavailableParts({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <p className="text-sm text-muted-foreground">
      {uiText("multipart.export.unavailable", { count })}
    </p>
  );
}

function ExportEditor({
  set,
  options,
  choices,
  onChoices,
  onStarted,
  onClose,
}: {
  set: { id: number; name: string };
  options: ExportOptionsRead;
  choices: PartChoices;
  onChoices: (choices: PartChoices) => void;
  onStarted: (jobId: string) => void;
  onClose: () => void;
}) {
  const { bed, setBed, known } = useBedDraft();
  const [submitting, setSubmitting] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const draft = layoutRequest(choices, bed);
  const request = "request" in draft ? draft.request : null;
  const plan = useExportPlan(set.id, request);
  const shown = request ? plan.data : undefined;
  const settled = shown !== undefined && !plan.isPlaceholderData;
  const writes = shown !== undefined && shown.placed + shown.unmeasured.length > 0;

  async function submit() {
    if (!request || submitting) return;
    setSubmitting(true);
    setFailure(null);
    try {
      onStarted(await startExport(set, request, bed));
    } catch (cause) {
      setFailure(userMessage(cause));
      setSubmitting(false);
    }
  }

  return (
    <>
      <div className="flex min-h-0 flex-1 flex-col gap-4 p-(--dialog-inset)">
        <MultipartExportBed bed={bed} known={known} onChange={setBed} />
        <MultipartExportParts
          parts={options.parts}
          choices={choices}
          leftOut={shown?.left_out ?? []}
          onChange={onChoices}
        />
        <UnavailableParts count={options.unavailable_parts} />
      </div>
      <div className="flex shrink-0 flex-wrap items-end justify-between gap-4 border-t border-border bg-plate px-(--dialog-inset) py-4">
        <div
          role="status"
          aria-busy={request !== null && !settled}
          className="min-h-9 min-w-0 flex-1 content-center text-sm"
        >
          {"problem" in draft ? (
            <p className="text-muted-foreground">
              {uiText(PROBLEMS[draft.problem], { max: MAX_QUANTITY })}
            </p>
          ) : plan.error ? (
            <p className="text-destructive">{userMessage(plan.error)}</p>
          ) : shown ? (
            <PlanSummary plan={shown} />
          ) : (
            <p className="text-muted-foreground">{uiText("multipart.export.checking")}</p>
          )}
          {failure && (
            <p role="alert" className="mt-1 text-destructive">
              {failure}
            </p>
          )}
        </div>
        <div className="flex gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button
            type="button"
            loading={submitting}
            disabled={!settled || !writes}
            onClick={() => void submit()}
          >
            {uiText("multipart.export.action")}
          </Button>
        </div>
      </div>
    </>
  );
}

export function MultipartExportDialog({
  set,
  open,
  onClose,
}: {
  set: { id: number; name: string };
  open: boolean;
  onClose: () => void;
}) {
  useUiLocale();
  const options = useExportOptions(set.id);
  const [edits, setEdits] = useState<PartChoices | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={uiText("multipart.export.action")}
      description={uiText("multipart.export.description")}
      className="max-w-3xl"
      bodyClassName="flex min-h-0 flex-col p-0"
    >
      {jobId !== null ? (
        <>
          <div className="min-h-0 overflow-y-auto p-(--dialog-inset)">
            <MultipartExportProgress jobId={jobId} />
          </div>
          <div className="flex shrink-0 flex-wrap justify-end gap-2 border-t border-border bg-plate px-(--dialog-inset) py-4">
            <Button type="button" variant="outline" onClick={() => setJobId(null)}>
              {uiText("multipart.export.change")}
            </Button>
            <Button type="button" variant="outline" onClick={onClose}>
              {uiText("Close")}
            </Button>
          </div>
        </>
      ) : options.data ? (
        options.data.parts.length > 0 ? (
          <ExportEditor
            set={set}
            options={options.data}
            choices={edits ?? initialChoices(options.data.parts)}
            onChoices={setEdits}
            onStarted={setJobId}
            onClose={onClose}
          />
        ) : (
          <div className="space-y-2 p-(--dialog-inset) text-sm text-muted-foreground">
            <p>{uiText("multipart.export.empty")}</p>
            <UnavailableParts count={options.data.unavailable_parts} />
          </div>
        )
      ) : options.error ? (
        <div className="p-(--dialog-inset)">
          <ReadFailure
            title={uiText("multipart.export.loadError")}
            error={options.error}
            onRetry={
              options.error instanceof ApiError &&
              options.error.code === "multipart_export_unavailable"
                ? undefined
                : () => void options.refetch()
            }
            retrying={options.isFetching}
          />
        </div>
      ) : (
        <div aria-busy="true" className="space-y-4 p-(--dialog-inset)">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-64 w-full" />
        </div>
      )}
    </Modal>
  );
}
