import type { LibraryBatchOutcome } from "@/features/library/batch-edits";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { ApiError, getErrorMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { CollectionNodeRead } from "@/types";
import type { SelectedModel } from "@/types/library-browse";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySelection } from "./use-library-selection";

export type InterruptedReceipt = LibraryBatchOutcome & {
  undo: (() => Promise<LibraryBatchOutcome>) | null;
};
type BatchFailures = LibraryBatchOutcome["result"]["failed"];

/** What every command over the selection shares: its rows, one busy state, one review. */
export interface BatchRun {
  selection: LibrarySelection;
  entry: LibraryEntry;
  refresh: LibraryResult["refresh"];
  busy: boolean;
  setBusy: (busy: boolean) => void;
  review: (receipt: InterruptedReceipt, intent: string[], models: SelectedModel[]) => void;
}

export function folderFailure(collection: CollectionNodeRead, reason: string): string {
  return uiText("Folder {value1}: {value2}", { value1: collection.display_path, value2: reason });
}
export function modelFailures(failed: BatchFailures): string[] {
  return failed.map((failure) =>
    uiText("Model #{value1}: {value2}", {
      value1: String(failure.model_id),
      value2: getErrorMessage(failure.reason),
    }),
  );
}
export function restoreRefusal(reason: string): Error {
  return reason === "storage_cleanup_blocked"
    ? new ApiError(500, reason, reason)
    : new Error(reason);
}
export function warnSkipped(count: number, details: string[]) {
  toast.warning(uiText("{value1} skipped", { value1: String(count) }), details.join(" · "));
}
export function warnSkippedModels({ failed_count, failed }: LibraryBatchOutcome["result"]) {
  warnSkipped(
    failed_count,
    failed.map((failure) => `#${failure.model_id}: ${getErrorMessage(failure.reason)}`),
  );
}
