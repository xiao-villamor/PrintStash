import { ConfirmModal } from "@/components/ui/confirm-modal";
import { uiText } from "@/lib/locale";
import { useDocumentMutations } from "@/lib/queries/documents";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { DocumentListItem } from "@/types";

/** Confirms moving a document to trash, and does it. */
export function DeleteDocumentModal({
  document,
  onClose,
}: {
  document: DocumentListItem | null;
  onClose: () => void;
}) {
  const { remove } = useDocumentMutations();

  async function confirm() {
    if (!document) return;
    const session = getSessionVersion();
    try {
      await remove.mutateAsync({ id: document.id, session });
      if (getSessionVersion() === session) onClose();
    } catch (error) {
      if (getSessionVersion() === session) toast.error(error);
    }
  }

  return (
    <ConfirmModal
      open={document !== null}
      onClose={onClose}
      onConfirm={confirm}
      busy={remove.isPending}
      title={uiText("Delete document?")}
      description={
        document
          ? uiText('"{value1}" will be moved to trash.', { value1: document.name })
          : uiText("This document will be moved to trash.")
      }
    />
  );
}
