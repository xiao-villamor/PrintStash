import { memo, useCallback } from "react";

import { PrinterSettings } from "@/components/printer-settings/printer-settings";
import { CameraSettings } from "@/features/printers/cameras";
import { PrinterFailureAlertSettings } from "@/features/printers/failure-alerts";
import type { PrinterRead } from "@/types";
import type { PrinterCameras } from "./use-printer-cameras";
import type { PrinterTabs } from "./use-printer-tabs";

const RetainedPrinterSettings = memo(PrinterSettings);

/**
 * The printer's settings and its cameras', each for the account that may change them. The
 * retained form reads no live frame, so it is memoized and a frame never redraws the draft.
 */
export function PrinterSettingsTab({
  printer,
  cameras: { catalog, canManage },
  tabs: { active, open, keepsSettings },
}: {
  printer: PrinterRead;
  cameras: PrinterCameras;
  tabs: PrinterTabs;
}) {
  const openDiagnostics = useCallback(() => open("diagnostics"), [open]);
  const openMaintenance = useCallback(() => open("maintenance"), [open]);
  return (
    <>
      {keepsSettings && printer.access.can_admin && (
        <div hidden={active !== "settings"}>
          <RetainedPrinterSettings
            printer={printer}
            canEdit={printer.access.can_admin}
            key={printer.id}
            onDiagnostics={openDiagnostics}
            onMaintenance={openMaintenance}
          />
        </div>
      )}
      {active === "settings" && catalog && canManage && (
        <div id="camera-settings" className="max-w-4xl">
          <CameraSettings printer={printer.id} provider={printer.provider} catalog={catalog} />
        </div>
      )}
      {active === "settings" && printer.access.can_admin && (
        <div className="max-w-4xl">
          <PrinterFailureAlertSettings printer={printer.id} />
        </div>
      )}
    </>
  );
}
