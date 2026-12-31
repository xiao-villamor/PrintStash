import type { TrashCleanup } from "@/components/settings/use-trash-cleanup";
import type { TrashItems } from "@/components/settings/use-trash-items";
import { isModelPurge } from "@/components/settings/use-trash-operation";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { VaultConfigRead } from "@/types";

/** The confirmations of the Trash; an open one stays while the section changes. */
export function TrashDialogs({
  trash: { busy, purge, selection },
  cleanup,
  config,
}: {
  trash: TrashItems;
  cleanup: TrashCleanup;
  config: VaultConfigRead | undefined;
}) {
  const { t } = useI18n();
  const physicalDelete =
    config?.storage_operations?.physical_delete.allowed ??
    (config?.storage_tier ?? "unguarded") === "verified";
  return (
    <>
      <ConfirmModal
        open={purge.target !== null}
        onClose={purge.close}
        onConfirm={purge.confirm}
        busy={isModelPurge(busy)}
        title={physicalDelete ? uiText("Permanently delete?") : t("storage.catalogConfirmation")}
        description={
          physicalDelete
            ? uiText(
                purge.target?.kind === "multipart"
                  ? "multipart.purgeHelp"
                  : purge.target?.kind === "collection"
                    ? "trash.collectionPurgeHelp"
                    : "This will delete the model and all its files immediately. This cannot be undone.",
              )
            : t("storage.catalogOnly")
        }
        confirmLabel={physicalDelete ? uiText("Delete forever") : t("storage.catalogConfirmAction")}
      />
      <ConfirmModal
        open={selection.confirming}
        onClose={selection.close}
        onConfirm={selection.confirm}
        busy={busy === "selection"}
        title={
          physicalDelete
            ? uiText("trash.purgeSelectedTitle", {
                value1: String(selection.rows.length),
                count: selection.rows.length,
              })
            : t("storage.catalogConfirmation")
        }
        description={
          physicalDelete
            ? uiText(
                selection.rows.some((row) => row.kind === "collection")
                  ? "trash.purgeSelectedHelp"
                  : selection.rows.some((row) => row.kind === "multipart")
                    ? "multipart.purgeMixedHelp"
                    : "This will delete the selected models and all their files immediately. This cannot be undone.",
              )
            : t("storage.catalogOnly")
        }
        confirmLabel={physicalDelete ? uiText("Delete forever") : t("storage.catalogConfirmAction")}
      />
      <ConfirmModal
        open={cleanup.confirming}
        variant="default"
        onClose={() => cleanup.setConfirming(false)}
        onConfirm={cleanup.preview}
        busy={cleanup.running}
        title={uiText("Review expired items?")}
        description={uiText(
          "Create a list of items whose retention period has ended. Their expiry dates stay the same. Permanent deletion requires separate approval and a verified backup.",
        )}
        confirmLabel={uiText("Create preview")}
      />
    </>
  );
}
