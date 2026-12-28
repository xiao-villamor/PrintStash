import { useRef, useState } from "react";

import { useDocumentMutations } from "@/lib/queries/documents";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { DocumentRead } from "@/types";

type UploadOwner = { collectionId: number | null } | { modelId: number };

/**
 * Uploads files one after another; a refused file is reported and the rest go
 * on. `onUploaded` returns false to stop there.
 */
export function useDocumentUploads(
  owner: UploadOwner,
  onUploaded: (document: DocumentRead) => boolean,
) {
  const { upload } = useDocumentMutations();
  const running = useRef(false);
  const [progress, setProgress] = useState<{ index: number; count: number } | null>(null);

  async function uploadFiles(files: File[]) {
    if (!files.length || running.current) return;
    running.current = true;
    const session = getSessionVersion();
    try {
      for (const [at, file] of files.entries()) {
        if (getSessionVersion() !== session) return;
        setProgress({ index: at + 1, count: files.length });
        try {
          const document = await upload.mutateAsync({
            file,
            collectionId: "collectionId" in owner ? owner.collectionId : null,
            modelId: "modelId" in owner ? owner.modelId : undefined,
            session,
          });
          if (getSessionVersion() !== session || !onUploaded(document)) return;
        } catch (error) {
          if (getSessionVersion() === session) toast.error(error);
        }
      }
    } finally {
      running.current = false;
      setProgress(null);
    }
  }

  return { uploadFiles, progress };
}
