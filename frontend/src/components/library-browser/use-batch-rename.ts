import type { CollectionRename } from "@/components/batch-toolbar";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { parseApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import { folderFailure, warnSkipped, type BatchRun } from "./batch-run";

/** Renames the selected folders one by one and keeps selected those that changed meanwhile. */
export function useBatchRename({ selection, refresh, setBusy }: BatchRun) {
  const { renameCollection } = useTaxonomyCommands();
  const { collectionRows } = selection;
  async function rename(renames: CollectionRename[]): Promise<number[]> {
    setBusy(true);
    let succeeded = 0;
    const refused: number[] = [];
    const failedFolders: string[] = [];
    for (const { collection, name } of renames) {
      if (name.trim() === collection.name) continue;
      try {
        await renameCollection(collection.id, name, collection);
        succeeded += 1;
      } catch (error) {
        if (parseApiError(error).status === 412) refused.push(collection.id);
        else failedFolders.push(folderFailure(collection, userMessage(error)));
      }
    }
    if (succeeded) toast.success(uiText("collection.renameSuccess", { count: succeeded }));
    if (failedFolders.length) warnSkipped(failedFolders.length, failedFolders);
    void refresh();
    const settled = new Set(renames.map(({ collection }) => collection.id));
    const remaining = new Map(
      [...collectionRows].filter(([id]) => !settled.has(id) || refused.includes(id)),
    );
    if (remaining.size) selection.keepCollections(remaining);
    else selection.clear();
    setBusy(false);
    return refused;
  }

  return rename;
}
