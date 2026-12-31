import { useId } from "react";

import { OptionalFailureCategoryField } from "@/components/print-failure-category";
import { Button } from "@/components/ui/button";
import { OptionPicker } from "@/components/ui/option-picker";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FileRead } from "@/types";

import { RecordedRunField } from "./recorded-run-field";
import { UnlistedPrintFields } from "./unlisted-print-fields";
import type { RecordOutcome, ResultDraft } from "./use-result-draft";

const LISTED_OUTCOMES = ["completed", "failed"] as const satisfies readonly RecordOutcome[];
const UNLISTED_OUTCOMES = [
  ...LISTED_OUTCOMES,
  "cancelled",
] as const satisfies readonly RecordOutcome[];

function outcomeLabel(outcome: RecordOutcome): string {
  switch (outcome) {
    case "completed":
      return uiText("Success");
    case "failed":
      return uiText("Failed");
    case "cancelled":
      return uiText("Cancelled");
  }
}

function OutcomeField({ draft }: { draft: ResultDraft }) {
  const name = useId();
  return (
    <fieldset className="min-w-0">
      <legend className="mb-1.5 text-field font-medium">{uiText("Observed outcome")}</legend>
      <div className={cn("grid gap-2", draft.run ? "grid-cols-2" : "grid-cols-3")}>
        {(draft.run ? LISTED_OUTCOMES : UNLISTED_OUTCOMES).map((outcome) => (
          <label
            key={outcome}
            className="flex min-h-11 cursor-action items-center gap-3 rounded-lg border border-border bg-card px-3 text-sm hover:bg-muted has-checked:border-muted-foreground has-checked:bg-accent has-focus-visible:outline-2 has-focus-visible:outline-ring"
          >
            <input
              type="radio"
              name={name}
              className="size-4 shrink-0 accent-primary"
              checked={draft.outcome === outcome}
              onChange={() => draft.setOutcome(outcome)}
            />
            {outcomeLabel(outcome)}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function ResultFields({
  draft,
  gcodeFiles,
  focusNote,
  onImport,
}: {
  draft: ResultDraft;
  gcodeFiles: FileRead[];
  focusNote: boolean;
  onImport: () => void;
}) {
  const runName = useId();
  return (
    <div className="space-y-5 px-6 py-5">
      <div className="flex justify-end">
        <Button size="sm" variant="ghost" onClick={onImport}>
          {uiText("Import from printer")}
        </Button>
      </div>
      <OptionPicker
        label={uiText("G-code Revision")}
        searchPlaceholder={uiText("Search revisions")}
        value={draft.fileId}
        options={gcodeFiles.map((file) => ({
          value: file.id,
          label: `${uiText("Rev ")}${file.gcode_revision_number ?? file.version}${file.revision_label ? ` · ${file.revision_label}` : ""}`,
          description: file.original_filename,
        }))}
        onChange={draft.chooseRevision}
      />
      {draft.runs.length > 0 && (
        <RecordedRunField
          name={runName}
          runs={draft.runs}
          value={draft.chosenRun}
          onChange={draft.chooseRun}
          disabled={draft.submitting}
        />
      )}
      {draft.chosenRun !== null && <OutcomeField draft={draft} />}
      {draft.run && draft.outcome === "failed" && (
        <OptionalFailureCategoryField
          value={draft.cause}
          onChange={draft.setCause}
          disabled={draft.submitting}
        />
      )}
      {draft.chosenRun === "unlisted" && (
        <UnlistedPrintFields
          draft={draft.unlisted}
          revision={gcodeFiles.find((file) => file.id === draft.fileId)}
          outcome={draft.outcome}
          focusNote={focusNote}
          disabled={draft.submitting}
        />
      )}
    </div>
  );
}
