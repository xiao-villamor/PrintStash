import { useQueryClient } from "@tanstack/react-query";
import { tagLibraryModels, type LibraryEditReceipt } from "@/features/library/batch-edits";
import { uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { SelectedModel } from "@/types/library-browse";
import { warnSkippedModels, type BatchRun } from "./batch-run";

/** Adds and removes tags on the selected Models, and restores them on undo. */
export function useBatchTags({ selection, refresh, setBusy, review }: BatchRun) {
  const queryClient = useQueryClient();
  async function undoTags(session: number, receipt: LibraryEditReceipt, models: SelectedModel[]) {
    try {
      const outcome = await receipt.undo();
      requireSessionVersion(session);
      void refresh();
      if (outcome.completion.status === "interrupted") {
        review({ ...outcome, undo: null }, [uiText("Undo result")], models);
        return;
      }
      if (outcome.result.failed_count) warnSkippedModels(outcome.result);
      else toast.success(uiText("Tags restored"));
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    }
  }

  async function tag(add: string[], remove: string[]) {
    setBusy(true);
    const session = getSessionVersion();
    try {
      const models = selection.pickedModels();
      const receipt = await tagLibraryModels(queryClient, models, add, remove);
      requireSessionVersion(session);
      if (receipt.completion.status === "interrupted") {
        review(
          receipt,
          [
            uiText("Add tags: {value1}", { value1: add.join(", ") }),
            uiText("Remove tags: {value1}", { value1: remove.join(", ") }),
          ],
          models,
        );
        void refresh();
        return;
      }
      const { result } = receipt;
      if (result.succeeded_count)
        toast.undo(uiText("Tagged {value1}", { value1: String(result.succeeded_count) }), () =>
          undoTags(session, receipt, models),
        );
      if (result.failed_count) warnSkippedModels(result);
      void refresh();
      selection.clear();
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    } finally {
      if (session === getSessionVersion()) setBusy(false);
    }
  }

  return tag;
}
