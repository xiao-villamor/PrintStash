import { ChevronRight } from "lucide-react";

import { useObservedText, type ObservedText } from "@/features/printers/observed/text";
import { printReviewLabel } from "@/features/printers/outcomes";
import { failureCategoryLabel } from "@/lib/failure-categories";
import { formatDuration, formatGrams, timeAgo } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { ModelPrintJobRead } from "@/types";

import { jobInstant } from "./presentation";
import { knownState, noPrintNote, printJobErrorText, printTitle } from "./print-job-text";
import { PrintStateDot } from "./print-state-badge";

function endReason(job: ModelPrintJobRead, observed: ObservedText | null): string | null {
  if (job.review) return printReviewLabel(job.review);
  if (job.state !== "failed" && job.state !== "cancelled") return null;
  const category = job.failure_category;
  if (category !== null && category !== "unknown" && category !== "user_cancelled")
    return failureCategoryLabel(category);
  if (job.error) return printJobErrorText(job, job.error, observed).replace(/[.。]$/, "");
  return job.state === "failed" ? uiText("Reason not given") : null;
}

/** One print of the Model: what happened, where and when. Pressing it opens the rest. */
export function PrintHistoryRow({
  job,
  showRevision,
  onOpen,
}: {
  job: ModelPrintJobRead;
  showRevision: boolean;
  onOpen: () => void;
}) {
  useUiLocale();
  const reason = endReason(job, useObservedText());
  const facts = [
    showRevision &&
      job.gcode_revision_number !== null &&
      uiText("Rev {value1}", { value1: String(job.gcode_revision_number) }),
    timeAgo(jobInstant(job)),
    job.actual_duration_s !== null && formatDuration(job.actual_duration_s),
    job.filament_used_g !== null && formatGrams(job.filament_used_g),
    noPrintNote(job),
  ].filter(Boolean);
  return (
    <li className="border-t border-border first:border-t-0">
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={onOpen}
        className="flex w-full items-center gap-3 px-3.5 py-2 text-start transition-colors duration-press hover:bg-popover-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <PrintStateDot state={knownState(job)} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{printTitle(job)}</span>
          <span className="flex text-xs text-muted-foreground tabular-nums">
            {reason && (
              <>
                <span className="min-w-0 truncate">{reason}</span>
                <span className="whitespace-pre"> · </span>
              </>
            )}
            <span className="shrink-0">{facts.join(" · ")}</span>
          </span>
        </span>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      </button>
    </li>
  );
}
