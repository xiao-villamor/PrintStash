import { AttachmentIcon } from "@/components/model-attachments/attachment-icon";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { attachmentType } from "@/lib/attachment-type";
import { cn } from "@/lib/utils";
import type { DocumentListItem } from "@/types";

/** The picture itself for an image, the icon of its type for anything else. */
export function AttachmentThumbnail({
  document,
  className,
}: {
  document: DocumentListItem;
  className?: string;
}) {
  const type = attachmentType(document);
  const icon = (
    <span className="flex size-full items-center justify-center text-muted-foreground">
      <AttachmentIcon type={type} className="size-4" />
    </span>
  );
  return (
    <ProtectedThumbnail
      path={type === "image" ? `/api/v1/documents/${document.id}/file` : null}
      alt=""
      placeholder={icon}
      className={cn("overflow-hidden rounded-md bg-muted", className)}
      imageClassName="size-full object-cover"
    />
  );
}
