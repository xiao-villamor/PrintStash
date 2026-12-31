import { useState } from "react";
import { Camera } from "lucide-react";

import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { parseApiInstant } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { FinishPhoto } from "./presentation";

export function PrintPhotoThumbnail({
  photo,
  onOpen,
  className,
}: {
  photo: FinishPhoto;
  onOpen: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label={uiText("Open the photo of {title}", { title: photo.title })}
      className={cn(
        "block aspect-video w-20 shrink-0 cursor-action overflow-hidden rounded-md border border-border bg-preview-image-matte focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        className,
      )}
    >
      <ProtectedThumbnail
        path={`${photo.path}?size=thumbnail`}
        alt=""
        className="grid size-full place-items-center text-muted-foreground"
        imageClassName="size-full object-cover"
        placeholder={<Camera className="size-4" aria-hidden />}
        loadingPlaceholder={<Skeleton className="size-full rounded-none" />}
      />
    </button>
  );
}

export function PrintPhotoDialog({
  photo,
  alt,
  onClose,
}: {
  photo: FinishPhoto | null;
  alt?: string;
  onClose: () => void;
}) {
  const finished = parseApiInstant(photo?.finishedAt);
  return (
    <Modal
      open={photo !== null}
      onClose={onClose}
      title={photo?.title}
      description={finished?.toLocaleString(currentLocale(), {
        dateStyle: "medium",
        timeStyle: "short",
      })}
      className="max-w-5xl"
    >
      {photo && (
        <ProtectedThumbnail
          eager
          path={`${photo.path}?size=original`}
          alt={alt ?? uiText("Photo of {title} when it ended", { title: photo.title })}
          className="grid aspect-video max-h-[70vh] w-full place-items-center overflow-hidden rounded-md bg-preview-image-matte"
          imageClassName="size-full min-h-0 object-contain"
          placeholder={
            <p role="status" className="p-4 text-sm text-muted-foreground">
              {uiText("The photo could not be loaded.")}
            </p>
          }
          loadingPlaceholder={<Skeleton className="size-full rounded-none" />}
        />
      )}
    </Modal>
  );
}

/** The small photo of a print that opens large. */
export function PrintPhoto({
  photo,
  className,
}: {
  photo: FinishPhoto | null;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  if (photo === null) return null;
  return (
    <>
      <PrintPhotoThumbnail photo={photo} onOpen={() => setOpen(true)} className={className} />
      <PrintPhotoDialog photo={open ? photo : null} onClose={() => setOpen(false)} />
    </>
  );
}
