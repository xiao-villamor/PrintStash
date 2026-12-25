import { warmImport } from "@/lib/lazy-component";

export const loadUploadModal = () =>
  import("@/components/upload-modal").then((module) => ({ default: module.UploadModal }));

/**
 * An idle Library should not compete with its own thumbnails for the Upload
 * bundle. A real open owns error recovery through lazyImport.
 */
export function warmUploadModal() {
  warmImport(loadUploadModal);
}
