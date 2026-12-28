import { useEffect, useRef } from "react";

import { AttachmentThumbnail } from "@/components/model-attachments/attachment-thumbnail";
import { attachmentFormat } from "@/lib/attachment-type";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";
import type { DocumentListItem } from "@/types";

/** Every attachment beside the open one: a named column, or a strip of pictures when narrow. */
export function AttachmentRail({
  documents,
  activeId,
  onSelect,
}: {
  documents: readonly DocumentListItem[];
  activeId: number;
  onSelect: (id: number) => void;
}) {
  const active = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    active.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [activeId]);
  return (
    <nav
      aria-label={uiText("Attachments")}
      className="shrink-0 overflow-auto border-border max-lg:border-t lg:w-64 lg:border-r"
    >
      <ul className="flex gap-1 p-2 lg:flex-col">
        {documents.map((document) => {
          const current = document.id === activeId;
          return (
            <li key={document.id} className="shrink-0">
              <button
                ref={current ? active : undefined}
                type="button"
                aria-current={current || undefined}
                aria-label={document.name}
                title={document.name}
                onClick={() => onSelect(document.id)}
                className={cn(
                  "flex w-full items-center gap-3 rounded-md p-1.5 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset",
                  current && "bg-accent text-accent-foreground hover:bg-accent",
                )}
              >
                <AttachmentThumbnail document={document} className="size-11 shrink-0" />
                <span className="min-w-0 max-lg:hidden">
                  <span className="line-clamp-2 text-sm wrap-anywhere">{document.name}</span>
                  <span className="block text-xs text-muted-foreground">
                    {attachmentFormat(document)}
                  </span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
