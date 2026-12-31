import { useQueryClient } from "@tanstack/react-query";
import { moveLibraryModels, type LibraryEditReceipt } from "@/features/library/batch-edits";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { CollectionNodeRead } from "@/types";
import type { SelectedModel } from "@/types/library-browse";
import {
  folderFailure,
  modelFailures,
  warnSkipped,
  warnSkippedModels,
  type BatchRun,
} from "./batch-run";

/** Moves the selected Models and folders together, and puts both back on undo. */
export function useBatchMove({ selection, refresh, setBusy, review }: BatchRun) {
  const queryClient = useQueryClient();
  const { moveCollection } = useTaxonomyCommands();
  const { selectedCollections } = selection;
  async function undoMove(
    session: number,
    receipt: LibraryEditReceipt | null,
    models: SelectedModel[],
    collections: CollectionNodeRead[],
  ) {
    try {
      requireSessionVersion(session);
      const outcome = await receipt?.undo();
      requireSessionVersion(session);
      if (outcome?.completion.status === "interrupted") {
        review({ ...outcome, undo: null }, [uiText("Undo result")], models);
        void refresh();
        return;
      }
      for (const collection of collections) {
        requireSessionVersion(session);
        await moveCollection(collection.id, collection.parent_id);
      }
      requireSessionVersion(session);
      void refresh();
      if (outcome?.result.failed_count) warnSkippedModels(outcome.result);
      else toast.success(uiText("Move undone"));
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    }
  }

  async function move(target: string, parentId: number | null) {
    setBusy(true);
    let succeeded = 0;
    let failed = 0;
    let receipt: LibraryEditReceipt | null = null;
    const movedCollections: CollectionNodeRead[] = [];
    const failureDetails: string[] = [];
    const session = getSessionVersion();
    try {
      const models = selection.pickedModels();
      if (models.length) {
        receipt = await moveLibraryModels(queryClient, models, target);
        requireSessionVersion(session);
        succeeded += receipt.result.succeeded_count;
        failed += receipt.result.failed_count;
        failureDetails.push(...modelFailures(receipt.result.failed));
      }
      if (receipt?.completion.status === "interrupted") {
        review(
          receipt,
          [uiText("Move to: {value1}", { value1: target || uiText("None (root)") })],
          models,
        );
        void refresh();
        return;
      }
      for (const collection of selectedCollections) {
        requireSessionVersion(session);
        try {
          await moveCollection(collection.id, parentId);
          requireSessionVersion(session);
          succeeded += 1;
          movedCollections.push(collection);
        } catch (error) {
          requireSessionVersion(session);
          failed += 1;
          failureDetails.push(folderFailure(collection, userMessage(error)));
        }
      }
      if (succeeded)
        toast.undo(uiText("Moved {value1}", { value1: String(succeeded) }), () =>
          undoMove(session, receipt, models, movedCollections),
        );
      if (failed) warnSkipped(failed, failureDetails);
      void refresh();
      selection.clear();
    } catch (error) {
      if (session === getSessionVersion()) toast.error(error);
    } finally {
      if (session === getSessionVersion()) setBusy(false);
    }
  }

  return move;
}
