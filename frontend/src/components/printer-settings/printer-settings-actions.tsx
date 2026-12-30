import { createPortal } from "react-dom";

import { Button } from "@/components/ui/button";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { PrinterSettingsForm, PrinterSettingsModalActions } from "./use-printer-settings-form";

function savingState({ saving, dirty, discarded, saved }: PrinterSettingsForm) {
  if (saving) return "Saving…";
  if (dirty) return "Unsaved changes";
  if (discarded) return "Changes discarded";
  return saved ? "Saved" : null;
}

/** Save and discard: in the bar under the form, or in the footer of the dialog around it. */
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
  const state = savingState(form);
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
  if (!state && !onRemove) return null;
  return (
    <div className="printer-settings-bar">
      <span role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <span
          aria-hidden="true"
          className={cn(
            "size-2 shrink-0 rounded-full",
            form.dirty ? "bg-primary" : "bg-muted-foreground/40",
          )}
        />
        {state && uiText(state)}
      </span>
      <div className="flex flex-wrap gap-2">{buttons}</div>
    </div>
  );
}
