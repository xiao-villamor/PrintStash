import { useRef } from "react";

import { FieldErrors } from "@/components/ui/field-errors";
import { PrinterSettingsReview } from "@/features/printers/settings-review";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { canSchedulePrinter } from "@/lib/printer-providers";
import { PrinterConnectionSection } from "./printer-connection-section";
import { PrinterCostingSection } from "./printer-costing-section";
import { PrinterSettingsActions } from "./printer-settings-actions";
import { PrinterSettingsSection } from "./printer-settings-layout";
import { PrinterSettingsNav } from "./printer-settings-nav";
import {
  PrinterIdentitySection,
  PrinterNotesField,
  PrinterSchedulingSection,
} from "./printer-settings-sections";
import { PrinterSlicerSection } from "./printer-slicer-section";
import {
  usePrinterSettingsForm,
  type PrinterSettingsFormOptions,
} from "./use-printer-settings-form";
import "./printer-settings.css";

/** Edit one printer's identity, connection and scheduling, on its page or in a dialog. */
export function PrinterSettings({
  onCancel,
  onRemove,
  onDiagnostics,
  onMaintenance,
  ...options
}: PrinterSettingsFormOptions & {
  onCancel?: () => void;
  onRemove?: () => void;
  onDiagnostics?: () => void;
  onMaintenance?: () => void;
}) {
  useUiLocale();
  const { canEdit, modalActions } = options;
  const element = useRef<HTMLFormElement>(null);
  const form = usePrinterSettingsForm(element, options);
  const { compact, validation, review } = form;
  const canSchedule = canSchedulePrinter(form.printer);
  const fields = {
    printer: form.printer,
    draft: form.draft,
    edit: form.edit,
    compact,
    disabled: !canEdit || form.saving,
  };
  return (
    <div className={compact ? undefined : "printer-settings-layout"}>
      {!compact && (
        <PrinterSettingsNav unsaved={form.unsaved} canEdit={canEdit} canSchedule={canSchedule} />
      )}
      <FieldErrors errors={validation.errors}>
        <form
          id={modalActions?.formId}
          ref={element}
          {...validation.formProps}
          onSubmit={form.submit}
          className={compact ? "divide-y divide-border" : "min-w-0 space-y-4"}
        >
          <PrinterIdentitySection {...fields} />
          {canEdit && <PrinterCostingSection {...fields} />}
          <PrinterConnectionSection {...fields} onDiagnostics={onDiagnostics} />
          {canSchedule && <PrinterSchedulingSection {...fields} onMaintenance={onMaintenance} />}
          {!compact && canSchedule && <PrinterSlicerSection printerId={form.printer.id} />}
          {(!compact || !canSchedule) && (
            <PrinterSettingsSection
              compact={compact}
              id="notes"
              title={uiText("Operator notes")}
              description={uiText("Visible to everyone who can see this printer.")}
            >
              <PrinterNotesField {...fields} />
            </PrinterSettingsSection>
          )}
          {!canEdit && (
            <p className="text-xs text-warning">{uiText("Sign in to edit printer settings.")}</p>
          )}
          {form.error && (
            <p role="alert" className="text-xs text-destructive">
              {form.error}
            </p>
          )}
          <PrinterSettingsActions
            form={form}
            modalActions={modalActions}
            onCancel={onCancel}
            onRemove={onRemove}
          />
          <PrinterSettingsReview
            canSave={Boolean(form.draft.name.trim())}
            state={review.state}
            original={form.printer}
            onReview={review.open}
            onAdopt={review.adopt}
            onSave={review.save}
          />
        </form>
      </FieldErrors>
    </div>
  );
}
