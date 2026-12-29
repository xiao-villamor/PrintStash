import { useState } from "react";
import { useSettingsTrashCommand, type TrashRowKey } from "@/lib/queries/settings-trash";
import { useSessionChange } from "@/lib/use-session-change";

/**
 * What the Trash is busy with: the typed identity of the single entry being purged, or a
 * label for one of the bulk retention actions.
 */
export type TrashBusy = TrashRowKey | "expired" | "gc" | "selection";

export type TrashOperation = ReturnType<typeof useTrashOperation>;

/** Only a per-entry purge carries an identity; the bulk actions carry their label instead. */
export function isModelPurge(operation: TrashBusy | null): operation is TrashRowKey {
  return (
    operation !== null && operation !== "expired" && operation !== "gc" && operation !== "selection"
  );
}

/** The one Trash command that may run at a time, whether it touches entries or the cleanup plan. */
export function useTrashOperation() {
  const command = useSettingsTrashCommand();
  const [busy, setBusy] = useState<TrashBusy | null>(null);
  useSessionChange(() => setBusy(null));
  return { command, busy, setBusy };
}
