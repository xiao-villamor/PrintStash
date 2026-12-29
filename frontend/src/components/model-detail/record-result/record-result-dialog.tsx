import { useId, useState, type KeyboardEvent } from "react";
import { CircleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import type { FileRead, ModelPrintJobRead } from "@/types";

import { ImportFields } from "./import-fields";
import { ResultFields } from "./result-fields";
import { useHistoryImport } from "./use-history-import";
import { useResultDraft } from "./use-result-draft";

export type RecordMode = "manual" | "auto";

function isSubmitShortcut(event: KeyboardEvent) {
  return (
    !event.defaultPrevented &&
    !event.nativeEvent.isComposing &&
    !event.repeat &&
    !event.altKey &&
    !event.shiftKey &&
    (event.ctrlKey || event.metaKey) &&
    event.key === "Enter"
  );
}

export function RecordResultDialog({
  open,
  onClose,
  initialMode,
  initialFileId,
  asked,
  jobs,
  modelId,
  modelName,
  gcodeFiles,
  onJobCreated,
  onViewActivity,
}: {
  open: boolean;
  onClose: () => void;
  initialMode: RecordMode;
  initialFileId: number | null;
  asked: "completed" | "failed" | null;
  jobs: ModelPrintJobRead[];
  modelId: number;
  modelName?: string;
  gcodeFiles: FileRead[];
  onJobCreated: (job: ModelPrintJobRead) => void;
  onViewActivity?: () => void;
}) {
  const reasonId = useId();
  const [mode, setMode] = useState(initialMode);
  const draft = useResultDraft({
    jobs,
    modelId,
    initialFileId,
    asked,
    onJobCreated,
    onViewActivity,
    onSaved: onClose,
  });
  const history = useHistoryImport(modelId, onJobCreated);
  const manual = mode === "manual";
  const busy = draft.submitting || history.importing;

  return (
    <Modal
      open={open}
      onClose={() => {
        if (!busy) onClose();
      }}
      title={uiText(manual ? "modelDetail.recordResult" : "Import from printer")}
      description={manual ? modelName : undefined}
      dismissible={!busy}
      className={manual ? "max-w-170" : undefined}
      bodyClassName={manual ? "p-0" : undefined}
      footer={
        <>
          {manual && draft.blockedReason && (
            <p
              id={reasonId}
              className="me-auto flex items-center gap-2 text-sm text-muted-foreground"
            >
              <CircleAlert className="size-4 shrink-0 text-warning" aria-hidden />
              {draft.blockedReason}
            </p>
          )}
          <Button variant="outline" size="sm" disabled={busy} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          {manual ? (
            <Button
              size="sm"
              onClick={draft.submit}
              loading={draft.submitting}
              disabled={draft.blockedReason !== null}
              aria-describedby={draft.blockedReason ? reasonId : undefined}
            >
              {uiText(draft.run ? "Save" : "Save record")}
            </Button>
          ) : (
            <Button
              size="sm"
              onClick={history.run}
              loading={history.importing}
              disabled={history.printerId === null}
            >
              {uiText("Fetch & Import")}
            </Button>
          )}
        </>
      }
    >
      <div
        className="space-y-4"
        onKeyDown={(event) => {
          if (!manual || !isSubmitShortcut(event)) return;
          event.preventDefault();
          void draft.submit();
        }}
      >
        {manual ? (
          <ResultFields
            draft={draft}
            gcodeFiles={gcodeFiles}
            focusNote={asked === "failed"}
            onImport={() => setMode("auto")}
          />
        ) : (
          <ImportFields history={history} onRecordManually={() => setMode("manual")} />
        )}
      </div>
    </Modal>
  );
}
