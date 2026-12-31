import { DeferredDialog } from "@/components/deferred-dialog";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import { useRouter } from "@/lib/navigation";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import { loadUploadModal } from "./upload-modal-loader";
import type { LibraryUpload } from "./use-library-upload";

const UploadModal = lazyImport(loadUploadModal);

export function LibraryUploadDialog({ upload }: { upload: LibraryUpload }) {
  const router = useRouter();
  return (
    <DeferredDialog open={upload.open} title={uiText("Upload")} onClose={upload.close}>
      <UploadModal
        open={upload.open}
        onClose={() => {
          upload.close();
          upload.forgetPreload();
        }}
        onUploaded={async (result) => {
          if (!result) return;
          const session = getSessionVersion();
          toast.successAction(
            uiText(
              result.created
                ? "Created a new Model."
                : "Saved to an existing Model. Open it to review files and revisions.",
            ),
            uiText("Open Model"),
            () => {
              if (session === getSessionVersion()) router.push(`/models/${result.id}`);
            },
          );
        }}
        defaultCollection={upload.collection}
        preloadFiles={upload.preload?.files ?? null}
        preloadItems={upload.preload?.items ?? null}
        initialMode={upload.preload?.mode}
      />
    </DeferredDialog>
  );
}
