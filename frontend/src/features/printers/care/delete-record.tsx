import { ConfirmModal } from "@/components/ui/confirm-modal";
import { uiText } from "@/lib/locale";

import type { useRecordDeletion } from "./record-deletion";

export function DeleteRecordDialog({
  deletion,
}: {
  deletion: ReturnType<typeof useRecordDeletion>;
}) {
  return (
    <ConfirmModal
      open={deletion.asking}
      title={uiText("Delete maintenance record?")}
      description={uiText(
        "Remove this maintenance record? Printer routing and active prints remain unchanged.",
      )}
      confirmLabel={uiText("Delete")}
      busy={deletion.pending}
      onClose={deletion.dismiss}
      onConfirm={() => void deletion.confirm()}
    />
  );
}
