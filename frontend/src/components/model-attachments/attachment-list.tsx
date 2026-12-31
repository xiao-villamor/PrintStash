import { Trash2 } from "lucide-react";
import type { MouseEvent } from "react";

import { warmAttachment } from "@/components/model-attachments/attachment-reader";
import { AttachmentThumbnail } from "@/components/model-attachments/attachment-thumbnail";
import { Button } from "@/components/ui/button";
import { attachmentFormat } from "@/lib/attachment-type";
import { parseApiInstant, timeAgoShort } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import type { DocumentListItem } from "@/types";

interface ListProps {
  documents: readonly DocumentListItem[];
  onOpen: (id: number) => void;
  onDelete: (document: DocumentListItem) => void;
}

function opening(document: DocumentListItem, onOpen: (id: number) => void) {
  const warm = () => warmAttachment(document);
  return {
    onPointerEnter: warm,
    onFocus: warm,
    onClick(event: MouseEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      onOpen(document.id);
    },
  };
}

function DeleteButton({
  document,
  onDelete,
}: {
  document: DocumentListItem;
  onDelete: ListProps["onDelete"];
}) {
  if (document.effective_role !== "edit" && document.effective_role !== "admin") return null;
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      onClick={() => onDelete(document)}
      title={uiText("Delete document")}
      aria-label={uiText("Delete {value1}", { value1: document.name })}
      className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive pointer-coarse:size-11"
    >
      <Trash2 className="size-4" aria-hidden />
    </Button>
  );
}

export function DocumentRows({ documents, onOpen, onDelete }: ListProps) {
  return (
    <div className="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
      {documents.map((document) => (
        <div
          key={document.id}
          className="flex min-h-18 items-center justify-between gap-4 px-4 py-3.5"
        >
          <Link
            href={`/documents/${document.id}`}
            {...opening(document, onOpen)}
            className="flex min-w-0 flex-1 basis-48 items-center gap-3 hover:text-primary"
          >
            <AttachmentThumbnail document={document} className="size-9 shrink-0" />
            <span className="min-w-0">
              <span className="block text-sm font-medium wrap-anywhere text-foreground">
                {document.name}
              </span>
              <span className="mt-1 block text-xs text-muted-foreground">
                {attachmentFormat(document)}
                {" · "}
                {timeAgoShort(
                  parseApiInstant(document.updated_at)?.toISOString() ?? document.updated_at,
                )}
              </span>
            </span>
          </Link>
          <DeleteButton document={document} onDelete={onDelete} />
        </div>
      ))}
    </div>
  );
}

export function PhotoGrid({ documents, onOpen, onDelete }: ListProps) {
  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-3">
      {documents.map((document) => (
        <li key={document.id} className="min-w-0">
          <Link
            href={`/documents/${document.id}`}
            {...opening(document, onOpen)}
            aria-label={document.name}
            className="block rounded-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:outline-none"
          >
            <AttachmentThumbnail
              document={document}
              className="aspect-4/3 w-full rounded-md border border-border hover:border-border-strong"
            />
          </Link>
          <div className="mt-1 flex min-h-8 items-center gap-1">
            <span className="min-w-0 flex-1 truncate text-sm" title={document.name}>
              {document.name}
            </span>
            <DeleteButton document={document} onDelete={onDelete} />
          </div>
        </li>
      ))}
    </ul>
  );
}
