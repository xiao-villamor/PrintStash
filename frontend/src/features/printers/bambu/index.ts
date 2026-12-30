import { lazy } from "react";

export const MachineControls = lazy(() => import("./machine-controls"));
export const CardFolders = lazy(() => import("./card-folders"));
export { PrinterFileDownload } from "./printer-file-download";
export { startsOnItsScreen } from "./starts-on-its-screen";
export { readOnlyReason } from "./read-only";
export { PrintTimelapse } from "./print-timelapse";
