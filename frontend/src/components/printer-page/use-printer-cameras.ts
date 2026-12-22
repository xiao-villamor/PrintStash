import { useState } from "react";

import { cameraAccessDenied, useCameraCatalog } from "@/features/printers/cameras";
import { useSearchParams } from "@/lib/navigation";

/** Which cameras this account may see. The grant is separate from access to the printer. */
export function usePrinterCameras(printerId: number, signedIn: boolean) {
  const searchParams = useSearchParams();
  const query = useCameraCatalog(printerId, signedIn);
  const catalog = cameraAccessDenied(query.error) ? undefined : query.data;
  const [settingsOpen, setSettingsOpen] = useState(
    () => searchParams.get("settings") === "cameras",
  );
  return {
    catalog,
    canManage: catalog?.role === "manage",
    canView: Boolean(catalog?.cameras.some((camera) => camera.enabled)),
    /** The camera settings of an account that sees only the cameras, without the printer. */
    settingsOpen,
    setSettingsOpen,
  };
}

export type PrinterCameras = ReturnType<typeof usePrinterCameras>;
