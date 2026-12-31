import type { ReactNode } from "react";

import { uiText, type MessageKey } from "@/lib/locale";
import type {
  PrinterSettingsCompanionId,
  PrinterSettingsSectionId,
  UnsavedPrinterSettings,
} from "./printer-settings-draft";

export interface PrinterSettingsCompanion {
  id: PrinterSettingsCompanionId;
  content: ReactNode;
}

const companionLabels = {
  dispatchGrant: "dispatchGrant.title",
  cameras: "Cameras",
  failureAlerts: "failureAlerts.title",
} satisfies Record<PrinterSettingsCompanionId, MessageKey>;

/** Jumps to a section and marks the ones holding an unsaved edit. */
export function PrinterSettingsNav({
  unsaved,
  canEdit,
  canSchedule,
  companions,
}: {
  unsaved: UnsavedPrinterSettings;
  canEdit: boolean;
  canSchedule: boolean;
  companions: readonly PrinterSettingsCompanion[];
}) {
  const sections: { id: PrinterSettingsSectionId; label: string }[] = [
    { id: "identity", label: uiText("Identity & routing") },
    { id: "connection", label: uiText("Connection") },
    ...(canEdit ? [{ id: "costing" as const, label: uiText("Print costing") }] : []),
    ...(canSchedule ? [{ id: "scheduling" as const, label: uiText("Scheduling & release") }] : []),
    ...(canSchedule ? [{ id: "slicer" as const, label: uiText("slicer.title") }] : []),
    { id: "notes", label: uiText("Operator notes") },
    ...companions.map(({ id }) => ({ id, label: uiText(companionLabels[id]) })),
  ];
  const edited = new Set(
    Object.entries(unsaved).flatMap(([section, isEdited]) => (isEdited ? [section] : [])),
  );
  return (
    <nav aria-label={uiText("Settings sections")} className="printer-settings-nav">
      {sections.map(({ id, label }) => (
        <button
          key={id}
          type="button"
          onClick={() =>
            document.getElementById(`printer-settings-${id}`)?.scrollIntoView({ block: "start" })
          }
        >
          {label}
          {edited.has(id) && (
            <span
              role="img"
              aria-label={uiText("Unsaved changes")}
              className="size-1.5 shrink-0 rounded-full bg-primary"
            />
          )}
        </button>
      ))}
    </nav>
  );
}
