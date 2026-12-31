import { PageFailure } from "@/components/page-failure";
import { TabBar } from "@/components/ui/tabs";
import { CameraSettings, CameraViewer } from "@/features/printers/cameras";
import type { usePrinterResources } from "@/features/printers/queries";
import { ApiError, userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { CameraCatalog } from "@/lib/api/printer-cameras";
import type { PrinterCameras } from "./use-printer-cameras";

function PrinterCamerasOnly({
  printerId,
  catalog,
  cameras: { canManage, settingsOpen, setSettingsOpen },
}: {
  printerId: number;
  catalog: CameraCatalog;
  cameras: PrinterCameras;
}) {
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">{catalog.printer_name}</h1>
      {canManage && (
        <TabBar
          variant="framed"
          tabs={[
            { key: "viewer", label: uiText("Cameras") },
            { key: "settings", label: uiText("Camera settings") },
          ]}
          active={settingsOpen ? "settings" : "viewer"}
          onChange={(tab) => setSettingsOpen(tab === "settings")}
        />
      )}
      {canManage && settingsOpen ? (
        <CameraSettings printer={printerId} catalog={catalog} />
      ) : (
        <CameraViewer printer={printerId} cameras={catalog.cameras} />
      )}
    </div>
  );
}

function failureKind(error: Error) {
  if (!(error instanceof ApiError)) return "unavailable";
  if (error.status === 401) return "authentication";
  if (error.status === 403) return "forbidden";
  if (error.status === 404) return "not-found";
  return error.code === "network_unreachable" ? "offline" : "unavailable";
}

/**
 * The page while there is no printer to show: refused, deleted, unreachable or loading. A
 * camera grant does not need access to the printer, so its holder still sees the cameras.
 */
export function PrinterUnavailable({
  printerId,
  resources: { accessDenied, error, refreshAll },
  cameras,
}: {
  printerId: number;
  resources: ReturnType<typeof usePrinterResources>;
  cameras: PrinterCameras;
}) {
  if (cameras.catalog?.role && accessDenied)
    return <PrinterCamerasOnly printerId={printerId} catalog={cameras.catalog} cameras={cameras} />;
  if (error)
    return (
      <PageFailure
        kind={failureKind(error)}
        description={userMessage(error)}
        onRetry={() => void refreshAll()}
      />
    );
  return (
    <div className="w-full space-y-4">
      <div className="h-8 w-48 animate-pulse rounded bg-muted" />
      <div className="h-64 w-full animate-pulse rounded bg-muted" />
    </div>
  );
}
