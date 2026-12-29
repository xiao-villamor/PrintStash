import { Fragment, useId, useRef } from "react";

import { FieldErrors } from "@/components/ui/field-errors";
import { PrinterSettingsReview } from "@/features/printers/settings-review";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { canSchedulePrinter } from "@/lib/printer-providers";
import { PrinterConnectionSection } from "./printer-connection-section";
import { PrinterCostingSection } from "./printer-costing-section";
import { PrinterSettingsActions } from "./printer-settings-actions";
import { PrinterSettingsSection } from "./printer-settings-layout";
import { PrinterSettingsNav, type PrinterSettingsCompanion } from "./printer-settings-nav";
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

const NO_COMPANIONS: readonly PrinterSettingsCompanion[] = [];

/** Edit one printer's identity, connection and scheduling, on its page or in a dialog. */
export function PrinterSettings({
  onCancel,
  onRemove,
  onDiagnostics,
  onMaintenance,
  companions = NO_COMPANIONS,
  ...options
}: PrinterSettingsFormOptions & {
  onCancel?: () => void;
  onRemove?: () => void;
  onDiagnostics?: () => void;
  onMaintenance?: () => void;
  companions?: readonly PrinterSettingsCompanion[];
}) {
  useUiLocale();
  const { canEdit, modalActions } = options;
  const pageFormId = useId();
  const formId = modalActions?.formId ?? pageFormId;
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
        <PrinterSettingsNav
          unsaved={form.unsaved}
          canEdit={canEdit}
          canSchedule={canSchedule}
          companions={companions}
        />
      )}
      <div className={compact ? undefined : "min-w-0 space-y-4"}>
        <FieldErrors errors={validation.errors}>
          <form
            id={formId}
            ref={element}
            {...validation.formProps}
            onSubmit={form.submit}
            className={compact ? "divide-y divide-border" : "space-y-4"}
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
        {companions.map(({ id, content }) => (
          <Fragment key={id}>{content}</Fragment>
        ))}
        <PrinterSettingsActions
          form={form}
          formId={formId}
          modalActions={modalActions}
          onCancel={onCancel}
          onRemove={onRemove}
        />
      </div>
    </div>
  );
}
