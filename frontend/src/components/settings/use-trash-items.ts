import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { cleanupStatusMessage } from "@/components/settings/trash-format";
import { useAccountGuard } from "@/components/settings/use-account-guard";
import type { TrashOperation } from "@/components/settings/use-trash-operation";
import { useAuth } from "@/lib/auth-context";
import { onAuthChange } from "@/lib/auth-store";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { accessDenied } from "@/lib/queries/settings-access";
import {
  settingsTrashOptions,
  trashRowKey,
  type TrashReceipt,
  type TrashRow,
  type TrashRowKey,
} from "@/lib/queries/settings-trash";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { TrashPurgeRead, VaultConfigRead } from "@/types";

export type TrashItems = ReturnType<typeof useTrashItems>;

/**
 * The deleted entries, the ones selected, and restoring or purging them.
 *
 * A selection is worked through in order and stops at the first failure, with what is
 * left still selected. Storage that cannot prove a deletion makes a purge state that
 * the operator accepts the risk.
 */
export function useTrashItems(
  shown: boolean,
  { command, busy, setBusy }: TrashOperation,
  config: VaultConfigRead | undefined,
) {
  const { user } = useAuth();
  const { t } = useI18n();
  const accountCurrent = useAccountGuard();
  const trashRead = useQuery({ ...settingsTrashOptions(), enabled: !!user && shown });
  const trashItems =
    user && !(trashRead.isError && accessDenied(trashRead.error)) ? (trashRead.data ?? []) : [];
  const [trashPurgeResult, setTrashPurgeResult] = useState<TrashPurgeRead | null>(null);
  const [purgeTarget, setPurgeTarget] = useState<TrashRow | null>(null);
  const [trashSelection, setTrashSelection] = useState<ReadonlySet<TrashRowKey>>(() => new Set());
  const [purgeSelectionOpen, setPurgeSelectionOpen] = useState(false);
  useEffect(
    () =>
      onAuthChange(() => {
        setTrashPurgeResult(null);
        setPurgeTarget(null);
        setTrashSelection(new Set());
        setPurgeSelectionOpen(false);
      }),
    [],
  );
  const confirmStorageRisk =
    config?.storage_operations?.catalog_purge.confirmation_required ??
    (config?.storage_tier ?? "unguarded") !== "verified";

  async function restoreTrashItem(id: TrashRowKey) {
    const target = trashItems.find((item) => trashRowKey(item) === id);
    if (!target || trashRead.isError || busy !== null) return;
    const session = getSessionVersion();
    setBusy(id);
    try {
      await command.run({ kind: "restore", target, session });
      if (accountCurrent(session))
        toast.success(
          uiText(
            target.kind === "multipart"
              ? "multipart.restored"
              : target.kind === "collection"
                ? "trash.collectionRestored"
                : "Model restored.",
          ),
        );
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  function purgeTrashItem(id: TrashRowKey) {
    const target = trashItems.find((item) => trashRowKey(item) === id);
    if (target && !trashRead.isError) setPurgeTarget(target);
  }

  async function confirmPurge() {
    if (!purgeTarget || trashRead.isError || busy !== null) return;
    const target = purgeTarget;
    const session = getSessionVersion();
    setPurgeTarget(null);
    setBusy(trashRowKey(target));
    try {
      const receipt = await command.run({
        kind: "purge",
        target,
        session,
        confirmStorageRisk,
      });
      if (!accountCurrent(session)) return;
      if (receipt.kind !== "purged") throw new Error("Expected a purge receipt");
      setTrashPurgeResult(receipt.result);
      if (receipt.result.storage_cleanup_status === "completed")
        toast.success(cleanupStatusMessage(t, receipt.result));
      else toast.warning(cleanupStatusMessage(t, receipt.result));
    } catch (error) {
      if (accountCurrent(session)) toast.error(error);
    } finally {
      if (accountCurrent(session)) setBusy(null);
    }
  }

  const selectedTrash = trashItems.filter((item) => trashSelection.has(trashRowKey(item)));

  function toggleTrashItem(id: TrashRowKey) {
    setTrashSelection((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  function toggleAllTrash() {
    setTrashSelection(
      selectedTrash.length === trashItems.length ? new Set() : new Set(trashItems.map(trashRowKey)),
    );
  }

  async function runOnSelectedTrash(
    run: (target: TrashRow, session: number) => Promise<TrashReceipt>,
    done: (count: number) => string,
  ) {
    if (selectedTrash.length === 0 || trashRead.isError || busy !== null) return;
    const session = getSessionVersion();
    setBusy("selection");
    const finished = new Set<TrashRowKey>();
    let failure: unknown;
    try {
      for (const target of selectedTrash) {
        try {
          await run(target, session);
          finished.add(trashRowKey(target));
        } catch (error) {
          failure = error;
          break;
        }
      }
    } finally {
      if (accountCurrent(session)) {
        setTrashSelection((current) => new Set([...current].filter((id) => !finished.has(id))));
        setBusy(null);
        if (finished.size > 0) toast.success(done(finished.size));
        if (failure !== undefined) toast.error(failure);
      }
    }
  }

  function restoreSelectedTrash() {
    void runOnSelectedTrash(
      (target, session) => command.run({ kind: "restore", target, session }),
      (count) => uiText("trash.restoredCount", { value1: String(count), count }),
    );
  }

  function confirmPurgeSelectedTrash() {
    setPurgeSelectionOpen(false);
    void runOnSelectedTrash(
      (target, session) =>
        command.run({
          kind: "purge",
          target,
          session,
          confirmStorageRisk,
        }),
      (count) => uiText("trash.purgedCount", { value1: String(count), count }),
    );
  }

  return {
    read: trashRead,
    items: trashItems,
    busy,
    restore: restoreTrashItem,
    selection: {
      rows: selectedTrash,
      has: (id: TrashRowKey) => trashSelection.has(id),
      toggle: toggleTrashItem,
      toggleAll: toggleAllTrash,
      restore: restoreSelectedTrash,
      confirming: purgeSelectionOpen,
      ask: () => setPurgeSelectionOpen(true),
      close: () => setPurgeSelectionOpen(false),
      confirm: confirmPurgeSelectedTrash,
    },
    purge: {
      target: purgeTarget,
      ask: purgeTrashItem,
      close: () => setPurgeTarget(null),
      confirm: confirmPurge,
      result: trashPurgeResult,
    },
  };
}
