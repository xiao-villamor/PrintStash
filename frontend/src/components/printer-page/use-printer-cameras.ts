import { useState } from "react";

import { cameraAccessDenied, useCameraCatalog } from "@/features/printers/cameras";
import { useSearchParams } from "@/lib/navigation";

/**
 * Which cameras this account may see. The grant is separate from access to the printer;
 * `settingsOpen` serves an account that has only the cameras, which gets no other tabs.
 */
export function usePrinterCameras(printerId: number, signedIn: boolean) {
  const searchParams = useSearchParams();
  const query = useCameraCatalog(printerId, signedIn);
  const catalog = cameraAccessDenied(query.error) ? undefined : query.data;
  const canView = Boolean(catalog?.cameras.some((camera) => camera.enabled));
  const [settingsOpen, setSettingsOpen] = useState(
    () => searchParams.get("settings") === "cameras",
  );
  return {
    catalog,
    canManage: catalog?.role === "manage",
    canView,
    photographsFinish: canView && catalog?.photo_on_finish === true,
    settingsOpen,
    setSettingsOpen,
  };
}

export type PrinterCameras = ReturnType<typeof usePrinterCameras>;
