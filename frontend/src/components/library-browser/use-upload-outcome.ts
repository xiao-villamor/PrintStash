import { listLibrarySelection } from "@/lib/api/library-browse";
import { uiText } from "@/lib/locale";
import type { UploadedModelResult } from "@/lib/model-upload-result";
import { useRouter } from "@/lib/navigation";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { LibraryBrowseParams } from "@/types/library-browse";

type LibraryView = Omit<LibraryBrowseParams, "limit">;

async function leavesOut(view: LibraryView, modelId: number): Promise<boolean> {
  try {
    const { models } = await listLibrarySelection({ ...view, sort: "date-desc" });
    return models.every((model) => model.id !== modelId);
  } catch {
    return false;
  }
}

/**
 * Tell what an upload made and offer to open it. The Library stays where it is,
 * and the opened Model leads back to that same folder and filters.
 */
export function useUploadOutcome(view: LibraryView, href: string) {
  const router = useRouter();
  return async ({ id, created }: UploadedModelResult) => {
    const session = getSessionVersion();
    const hidden = created && (await leavesOut(view, id));
    if (session !== getSessionVersion()) return;
    toast.successAction(
      uiText(
        hidden
          ? "uploads.createdOutsideView"
          : created
            ? "Created a new Model."
            : "Saved to an existing Model. Open it to review files and revisions.",
      ),
      uiText("Open Model"),
      () => {
        if (session === getSessionVersion())
          router.push(`/models/${id}?${new URLSearchParams({ return: href })}`);
      },
    );
  };
}
