import { useId } from "react";

import { Button } from "@/components/ui/button";
import { Input, inputClasses } from "@/components/ui/input";
import { BedLabelSetting } from "@/features/printers/bed";
import { uiText } from "@/lib/locale";
import { PRINTER_MODEL_OPTIONS } from "@/lib/printer-providers";
import type { PrinterRead } from "@/types";
import type { PrinterSettingsDraft } from "./printer-settings-draft";
import {
  PrinterSettingField,
  PrinterSettingsSection,
  PrinterSettingToggle,
} from "./printer-settings-layout";

export interface PrinterSettingsSectionProps {
  printer: PrinterRead;
  draft: PrinterSettingsDraft;
  edit: (change: Partial<PrinterSettingsDraft>) => void;
  compact: boolean;
  disabled: boolean;
}

/** What the printer is called. The catalog only suggests a model: free text is allowed. */
export function PrinterIdentitySection({
  printer,
  draft,
  edit,
  compact,
  disabled,
}: PrinterSettingsSectionProps) {
  const hintId = useId();
  return (
    <PrinterSettingsSection
      compact={compact}
      columns
      id="identity"
      title={uiText("Identity & routing")}
      description={uiText("How this printer is named and grouped in the fleet.")}
    >
      <PrinterSettingField compact={compact} label={uiText("Name")} htmlFor="printer-edit-name">
        <Input
          id="printer-edit-name"
          value={draft.name}
          onChange={(e) => edit({ name: e.target.value })}
          required
          disabled={disabled}
        />
      </PrinterSettingField>
      <PrinterSettingField
        compact={compact}
        label={uiText("Model")}
        hint={uiText("Pick a known model or type your own")}
        hintId={`${hintId}-model`}
      >
        <Input
          list="printer-model-options"
          aria-describedby={compact ? `${hintId}-model` : undefined}
          value={draft.modelName}
          onChange={(e) => edit({ modelName: e.target.value })}
          placeholder={printer.detected_model ?? uiText("Auto-detected")}
          disabled={disabled}
        />
        <datalist id="printer-model-options">
          {PRINTER_MODEL_OPTIONS.map((model) => (
            <option key={model} value={model} />
          ))}
        </datalist>
      </PrinterSettingField>
      <PrinterSettingField
        compact={compact}
        label={uiText("Group")}
        hint={uiText("Optional farm grouping")}
        hintId={`${hintId}-group`}
      >
        <Input
          value={draft.group}
          aria-describedby={compact ? `${hintId}-group` : undefined}
          onChange={(e) => edit({ group: e.target.value })}
          placeholder={uiText("Workshop")}
          disabled={disabled}
        />
      </PrinterSettingField>
    </PrinterSettingsSection>
  );
}

export function PrinterMaterialSyncToggle({
  draft,
  edit,
  compact,
  disabled,
}: Omit<PrinterSettingsSectionProps, "printer">) {
  return (
    <PrinterSettingToggle
      compact={compact}
      title={uiText("Provider material sync")}
      description={uiText(
        "Import supported AMS or active-Spoolman state. Turn off to use manual state exclusively.",
      )}
      checked={draft.providerMaterialSync}
      onChange={(providerMaterialSync) => edit({ providerMaterialSync })}
      disabled={disabled}
    />
  );
}

export function PrinterNotesField({
  draft,
  edit,
  compact,
  disabled,
}: Omit<PrinterSettingsSectionProps, "printer">) {
  return (
    <PrinterSettingField compact={compact} label={uiText("Notes")}>
      <textarea
        value={draft.notes}
        onChange={(e) => edit({ notes: e.target.value })}
        rows={compact ? undefined : 2}
        disabled={disabled}
        className={
          compact
            ? inputClasses
            : "w-full resize-y rounded-md border border-input bg-field-surface px-3 py-2 text-sm text-foreground ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-disabled disabled:opacity-50"
        }
      />
    </PrinterSettingField>
  );
}

/** When the dispatcher may send work here. A dialog has no other section for the rest. */
export function PrinterSchedulingSection({
  printer,
  draft,
  edit,
  compact,
  disabled,
  onMaintenance,
}: PrinterSettingsSectionProps & {
  onMaintenance: (() => void) | undefined;
}) {
  const fields = { draft, edit, compact, disabled };
  return (
    <PrinterSettingsSection
      compact={compact}
      id="scheduling"
      title={uiText("Scheduling & release")}
      description={uiText("Control when the dispatcher may send new work here.")}
      action={
        !compact &&
        onMaintenance && (
          <Button size="xs" variant="outline" type="button" onClick={onMaintenance}>
            {uiText("Manage maintenance")}
          </Button>
        )
      }
    >
      {compact && <PrinterNotesField {...fields} />}
      {compact && <PrinterMaterialSyncToggle {...fields} />}
      <PrinterSettingToggle
        compact={compact}
        title={uiText("Require operator release")}
        description={uiText(
          "After a print completes, fails or is cancelled, also one started at the printer, block scheduling until an operator releases or holds the printer.",
        )}
        checked={draft.operatorReleaseRequired}
        onChange={(operatorReleaseRequired) => edit({ operatorReleaseRequired })}
        disabled={disabled}
      />
      {!compact && printer.operator_release_required && <BedLabelSetting printer={printer} />}
    </PrinterSettingsSection>
  );
}
