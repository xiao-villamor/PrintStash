import { useEffect, useState } from "react";
import type { UploadMode } from "@/components/upload-modal";
import type { BulkItem } from "@/lib/bulk-upload";
import { useRouter } from "@/lib/navigation";
import { toast } from "@/lib/toast";
import { subscribeUploadRequests } from "@/lib/upload-requests";
import type { LibraryAccess } from "./use-library-access";
import type { LibraryAddress } from "./use-library-address";

interface UploadPreload {
  files: File[];
  items?: BulkItem[];
  mode: UploadMode;
}

export type LibraryUpload = ReturnType<typeof useLibraryUpload>;

/**
 * The upload dialog's opening: from a button, a shell request, a link or dropped
 * files.
 *
 * The URL owns a linked upload until the dialog is dismissed, and permission has
 * to resolve before a member sees it. A `rejected` link is one this reader may
 * not perform; the address must drop it.
 */
export function useLibraryUpload(
  { searchParams }: LibraryAddress,
  destinationHref: string,
  { probe, canUpload, uploadCollection }: LibraryAccess,
  isAuthenticated: boolean,
) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [preload, setPreload] = useState<UploadPreload | null>(null);
  const [droppedOn, setDroppedOn] = useState<string | null>(null);
  const requested = searchParams.get("upload") === "1";
  useEffect(
    () =>
      subscribeUploadRequests(() => {
        setPreload(null);
        setDroppedOn(null);
        setOpen(true);
      }),
    [],
  );
  const rejected = requested && isAuthenticated && !canUpload && !probe.isPending;
  const rejection = rejected && probe.isError ? probe.error : null;
  useEffect(() => {
    if (rejection) toast.error(rejection);
  }, [rejection]);
  return {
    open: open || (requested && canUpload),
    preload,
    collection: droppedOn ?? uploadCollection,
    rejected,
    start() {
      setPreload(null);
      setDroppedOn(null);
      setOpen(true);
    },
    startWithFiles() {
      setPreload({ files: [], mode: "files" });
      setOpen(true);
    },
    startWithDrop(dropped: UploadPreload, collection: string | null) {
      setPreload(dropped);
      setDroppedOn(collection);
      setOpen(true);
    },
    close() {
      setOpen(false);
      if (requested) router.replace(destinationHref);
    },
    forgetPreload() {
      setPreload(null);
      setDroppedOn(null);
    },
  };
}
