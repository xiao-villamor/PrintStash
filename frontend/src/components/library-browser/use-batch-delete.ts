import { useQueryClient } from "@tanstack/react-query";
import { restoreLibraryModels, trashLibraryModels } from "@/features/library/batch-edits";
import { deleteLibraryMultipart } from "@/features/library/multipart";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { modelFailures, restoreRefusal, warnSkipped, type BatchRun } from "./batch-run";

/** Deletes sets, Models and folders in that order, while the visit that asked is on screen. */
export function useBatchDelete({ selection, entry, refresh, busy, setBusy }: BatchRun) {
  const queryClient = useQueryClient();
  const { deleteCollection } = useTaxonomyCommands();
  const { modelIds, multipartRows, selectedCollections } = selection;
  async function remove() {
    if (busy) return;
    const session = getSessionVersion();
    const isCurrent = () => selection.displays(entry) && session === getSessionVersion();
    const remainingMultipart = new Map(multipartRows);
    setBusy(true);
    let succeeded = 0;
    let failed = 0;
    const deletedModelIds: number[] = [];
    const failureDetails: string[] = [];
    try {
      for (const item of multipartRows.values()) {
        if (!isCurrent()) return;
        try {
          await deleteLibraryMultipart(queryClient, item.id, session);
          if (!isCurrent()) return;
          remainingMultipart.delete(item.id);
          succeeded += 1;
        } catch (error) {
          if (!isCurrent()) return;
          failed += 1;
          failureDetails.push(`${item.name}: ${userMessage(error)}`);
        }
      }
      selection.keepMultipart(remainingMultipart);
      if (modelIds.size) {
        const result = await trashLibraryModels(queryClient, [...modelIds]);
        if (!isCurrent()) return;
        succeeded += result.succeeded_count;
        failed += result.failed_count;
        deletedModelIds.push(...result.succeeded_ids);
        failureDetails.push(...modelFailures(result.failed));
      }
      for (const collection of selectedCollections) {
        try {
          if (!isCurrent()) return;
          await deleteCollection(collection.id, true);
          if (!isCurrent()) return;
          succeeded += 1;
        } catch {
          failed += 1;
          failureDetails.push(uiText("Folder: {value1}", { value1: collection.display_path }));
        }
      }
      if (deletedModelIds.length)
        toast.undo(
          uiText("models.trashed", {
            value1: String(deletedModelIds.length),
            count: Number(deletedModelIds.length),
          }),
          async () => {
            const { failed: refused } = await restoreLibraryModels(queryClient, deletedModelIds);
            void refresh();
            if (refused.length) toast.error(restoreRefusal(refused[0].reason));
            else toast.success(uiText("Models restored"));
          },
        );
      else if (succeeded) toast.success(uiText("Deleted {value1}", { value1: String(succeeded) }));
      if (failed) warnSkipped(failed, failureDetails);
      selection.clear();
      selection.keepMultipart(remainingMultipart);
    } catch (error) {
      if (isCurrent()) toast.error(error);
    } finally {
      if (isCurrent()) {
        if (succeeded > 0) void refresh();
        setBusy(false);
      }
    }
  }

  return remove;
}
