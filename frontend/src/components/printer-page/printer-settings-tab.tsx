import { memo, useCallback, useMemo } from "react";

import { PrinterSettings } from "@/components/printer-settings/printer-settings";
import type { PrinterSettingsCompanion } from "@/components/printer-settings/printer-settings-nav";
import { CameraSettings } from "@/features/printers/cameras";
import { PrinterDispatchGrantSettings } from "@/features/printers/dispatch-grant";
import { PrinterFailureAlertSettings } from "@/features/printers/failure-alerts";
import { needsDispatchGrant } from "@/lib/printer-providers";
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
  const { id, name, provider } = printer;
  const isAdmin = printer.access.can_admin;
  const isOpen = active === "settings";
  const cameraCatalog = isOpen && canManage ? catalog : undefined;
  const companions = useMemo<PrinterSettingsCompanion[]>(
    () => [
      ...(isOpen && isAdmin && needsDispatchGrant(provider)
        ? [
            {
              id: "dispatchGrant" as const,
              content: <PrinterDispatchGrantSettings printer={{ id, name, provider }} />,
            },
          ]
        : []),
      ...(cameraCatalog
        ? [
            {
              id: "cameras" as const,
              content: <CameraSettings printer={id} provider={provider} catalog={cameraCatalog} />,
            },
          ]
        : []),
      ...(isOpen && isAdmin
        ? [
            {
              id: "failureAlerts" as const,
              content: <PrinterFailureAlertSettings printer={id} />,
            },
          ]
        : []),
    ],
    [cameraCatalog, id, isAdmin, isOpen, name, provider],
  );
  if (!isAdmin) {
    return (
      cameraCatalog && (
        <div className="max-w-4xl">
          <CameraSettings printer={id} provider={provider} catalog={cameraCatalog} />
        </div>
      )
    );
  }
  return (
    keepsSettings && (
      <div hidden={!isOpen}>
        <RetainedPrinterSettings
          printer={printer}
          canEdit
          key={id}
          onDiagnostics={openDiagnostics}
          onMaintenance={openMaintenance}
          companions={companions}
        />
      </div>
    )
  );
}
