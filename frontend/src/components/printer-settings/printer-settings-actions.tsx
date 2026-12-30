import { createPortal } from "react-dom";

import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import type { PrinterSettingsForm, PrinterSettingsModalActions } from "./use-printer-settings-form";

/**
 * Save and discard: in the footer of the dialog around the form, or in a bar over the page
 * that is there only while something is unsaved.
 */
export function PrinterSettingsActions({
  form,
  formId,
  modalActions,
  onCancel,
  onRemove,
}: {
  form: PrinterSettingsForm;
  formId: string;
  modalActions: PrinterSettingsModalActions | undefined;
  onCancel: (() => void) | undefined;
  onRemove: (() => void) | undefined;
}) {
  const buttons = (
    <>
      {onRemove && (
        <Button
          type="button"
          variant="danger"
          className="mr-auto text-destructive"
          disabled={form.saving}
          onClick={onRemove}
        >
          {uiText("Remove printer")}
        </Button>
      )}
      <Button
        type="button"
        variant="outline"
        disabled={!form.canDiscard}
        onClick={onCancel ?? form.discard}
      >
        {uiText(form.compact ? "Cancel" : "Discard changes")}
      </Button>
      <Button type="submit" form={formId} loading={form.saving} disabled={!form.canSave}>
        {uiText("Save changes")}
      </Button>
    </>
  );
  if (modalActions) return modalActions.target && createPortal(buttons, modalActions.target);
  if (!form.dirty && !form.saving) return null;
  return (
    <div className="printer-settings-bar">
      <span role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-primary" />
        {uiText(form.saving ? "Saving…" : "Unsaved changes")}
      </span>
      <div className="flex flex-wrap gap-2">{buttons}</div>
    </div>
  );
}
