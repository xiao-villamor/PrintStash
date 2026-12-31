import { Button } from "@/components/ui/button";
import { Modal } from "@/components/ui/modal";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";

/** Asks what to do with unsaved work before a held navigation goes on. */
export function LeaveDocumentDialog({
  open,
  name,
  saving,
  canSave,
  onSave,
  onDiscard,
  onStay,
}: {
  open: boolean;
  name: string;
  saving: boolean;
  canSave: boolean;
  onSave: () => void;
  onDiscard: () => void;
  onStay: () => void;
}) {
  useUiLocale();
  return (
    <Modal
      open={open}
      onClose={onStay}
      variant="confirmation"
      dismissible={!saving}
      title={uiText("documents.leaveTitle")}
      description={uiText("documents.leaveDescription", { name })}
      footer={
        <>
          <Button type="button" variant="danger" disabled={saving} onClick={onDiscard}>
            {uiText("Discard changes")}
          </Button>
          <Button type="button" variant="outline" disabled={saving} onClick={onStay}>
            {uiText("documents.keepEditing")}
          </Button>
          <Button
            type="button"
            loading={saving}
            disabled={!canSave}
            onClick={onSave}
            data-autofocus=""
          >
            {uiText("documents.leaveSave")}
          </Button>
        </>
      }
    />
  );
}
