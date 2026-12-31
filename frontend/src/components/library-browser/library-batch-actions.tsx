import { Suspense, useState } from "react";
import { LibraryBatchRecovery } from "@/components/library-batch-recovery";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { lazyImport } from "@/lib/lazy-component";
import { getSessionVersion } from "@/lib/session-transport";
import type { ModelListItem, TagRead } from "@/types";
import type { SelectedModel } from "@/types/library-browse";
import type { BatchRun, InterruptedReceipt } from "./batch-run";
import { useBatchDelete } from "./use-batch-delete";
import { useBatchMove } from "./use-batch-move";
import { useBatchRename } from "./use-batch-rename";
import { useBatchTags } from "./use-batch-tags";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySelection } from "./use-library-selection";

const BatchToolbar = lazyImport(() =>
  import("@/components/batch-toolbar").then((module) => ({ default: module.BatchToolbar })),
);

function useBatchCommands(selection: LibrarySelection, { entry, refresh }: LibraryResult) {
  const [busy, setBusy] = useState(false);
  const [recovery, setRecovery] = useState<{
    entry: LibraryEntry;
    receipt: InterruptedReceipt;
    intent: string[];
    models: SelectedModel[];
  } | null>(null);
  const run: BatchRun = {
    selection,
    entry,
    refresh,
    busy,
    setBusy,
    review: (receipt, intent, models) => setRecovery({ entry, receipt, intent, models }),
  };
  return {
    busy,
    rename: useBatchRename(run),
    move: useBatchMove(run),
    remove: useBatchDelete(run),
    tag: useBatchTags(run),
    recovery: recovery?.entry === entry && entry.session === getSessionVersion() ? recovery : null,
    closeRecovery() {
      setRecovery(null);
      selection.clear();
    },
  };
}

/**
 * Writes over the whole selection: rename, move, tag and delete, their undo, and
 * the review of one that was cut short.
 *
 * The first selection loads the tools. They stay mounted afterwards, so clearing
 * the selection can finish the existing exit and dialog lifecycle. Documents
 * offers no batch tools (`available`), but an interrupted batch is still reviewed
 * there.
 */
export function LibraryBatchActions({
  selection,
  result,
  tags,
  available,
  isAdmin,
  onGroup,
}: {
  selection: LibrarySelection;
  result: LibraryResult;
  tags: TagRead[];
  available: boolean;
  isAdmin: boolean;
  onGroup: ((models: ModelListItem[]) => void) | null;
}) {
  const { busy, recovery, ...commands } = useBatchCommands(selection, result);
  const { modelIds } = selection;
  const [activated, setActivated] = useState(false);
  if (selection.count > 0 && !activated) setActivated(true);
  return (
    <>
      {recovery && (
        <LibraryBatchRecovery
          key={recovery.entry.key}
          receipt={recovery.receipt}
          intent={recovery.intent}
          models={recovery.models}
          onChanged={() => void result.refresh()}
          onClose={commands.closeRecovery}
        />
      )}
      {available && activated && (
        <Suspense fallback={null}>
          <BatchToolbar
            modelCount={modelIds.size}
            multipartCount={selection.multipartRows.size}
            selectedCollections={selection.selectedCollections}
            tags={tags}
            busy={busy || recovery !== null}
            canMoveToRoot={isAdmin}
            onMoveSelection={commands.move}
            onRenameCollections={commands.rename}
            onApplyTags={commands.tag}
            onDeleteSelection={commands.remove}
            onGroupAsMultipart={
              onGroup && modelIds.size > 0
                ? () => onGroup(result.listing.models.filter((model) => modelIds.has(model.id)))
                : undefined
            }
          />
        </Suspense>
      )}
    </>
  );
}
