import { DeferredDialog } from "@/components/deferred-dialog";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import { loadUploadModal } from "./upload-modal-loader";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryUpload } from "./use-library-upload";
import { useUploadOutcome } from "./use-upload-outcome";

const UploadModal = lazyImport(loadUploadModal);

export function LibraryUploadDialog({
  upload,
  view,
  href,
}: {
  upload: LibraryUpload;
  view: LibraryPages["params"];
  href: string;
}) {
  const announce = useUploadOutcome(view, href);
  return (
    <DeferredDialog open={upload.open} title={uiText("Upload")} onClose={upload.close}>
      <UploadModal
        open={upload.open}
        onClose={() => {
          upload.close();
          upload.forgetPreload();
        }}
        onUploaded={async (result) => {
          if (result) await announce(result);
        }}
        defaultCollection={upload.collection}
        preloadFiles={upload.preload?.files ?? null}
        preloadItems={upload.preload?.items ?? null}
        initialMode={upload.preload?.mode}
      />
    </DeferredDialog>
  );
}
