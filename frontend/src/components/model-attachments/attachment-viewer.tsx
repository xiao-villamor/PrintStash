import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useEffectEvent, useId, useState } from "react";

import { CodeUnavailable } from "@/components/code-unavailable";
import { AttachmentRail } from "@/components/model-attachments/attachment-rail";
import { attachmentReader } from "@/components/model-attachments/attachment-reader";
import { Button } from "@/components/ui/button";
import { ModalShell } from "@/components/ui/modal";
import { attachmentFormat } from "@/lib/attachment-type";
import { useOnDemand } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { DocumentListItem } from "@/types";

function ownsArrows(target: EventTarget | null) {
  if (!(target instanceof Element)) return false;
  if (target.closest("input, select, textarea, video, [contenteditable='true']")) return true;
  for (let node: Element | null = target; node; node = node.parentElement)
    if (
      node.role !== "dialog" &&
      node.scrollWidth > node.clientWidth &&
      node.closest("[role=region]")
    )
      return true;
  return false;
}

/** Reads a Model's attachments one at a time, without going back to the list between them. */
export function AttachmentViewer({
  documents,
  activeId,
  open,
  onSelect,
  onClose,
}: {
  documents: readonly DocumentListItem[];
  activeId: number;
  open: boolean;
  onSelect: (id: number) => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const reader = useOnDemand(attachmentReader);
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);
  const index = documents.findIndex((document) => document.id === activeId);
  const document = documents[index];
  const several = documents.length > 1;

  const step = useEffectEvent((offset: -1 | 1) => {
    const next = documents[index + offset];
    if (next) onSelect(next.id);
  });
  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent) {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if (ownsArrows(event.target)) return;
      event.preventDefault();
      step(event.key === "ArrowLeft" ? -1 : 1);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  if (!document) return null;
  const turn = (offset: -1 | 1) => () => {
    const next = documents[index + offset];
    if (next) onSelect(next.id);
  };
  return (
    <ModalShell
      open={open}
      onClose={onClose}
      labelledBy={titleId}
      className="flex h-[calc(100dvh-2rem)] w-full flex-col overflow-hidden rounded-lg border border-border-strong bg-card text-card-foreground shadow-dialog"
    >
      <header className="flex shrink-0 items-center gap-2 border-b border-border py-2 pr-2 pl-4">
        <div className="min-w-0 flex-1">
          <h2 id={titleId} className="truncate text-sm font-semibold" title={document.name}>
            {document.name}
          </h2>
          <p className="text-xs text-muted-foreground">
            {attachmentFormat(document)}
            {several &&
              ` · ${uiText("documents.position", { index: index + 1, count: documents.length })}`}
          </p>
        </div>
        {several && (
          <div className="flex gap-1 max-sm:hidden">
            <Button
              variant="outline"
              size="icon-sm"
              className="pointer-coarse:size-11"
              disabled={index === 0}
              onClick={turn(-1)}
              title={uiText("documents.previous")}
              aria-label={uiText("documents.previous")}
            >
              <ChevronLeft className="size-4" aria-hidden />
            </Button>
            <Button
              variant="outline"
              size="icon-sm"
              className="pointer-coarse:size-11"
              disabled={index === documents.length - 1}
              onClick={turn(1)}
              title={uiText("documents.next")}
              aria-label={uiText("documents.next")}
            >
              <ChevronRight className="size-4" aria-hidden />
            </Button>
          </div>
        )}
        <div ref={setActionsSlot} className="flex gap-2" />
        <Button
          variant="ghost"
          size="icon-sm"
          className="pointer-coarse:size-11"
          onClick={onClose}
          aria-label={uiText("Close")}
        >
          <X className="size-4" aria-hidden />
        </Button>
      </header>
      <div className="flex min-h-0 flex-1 max-lg:flex-col-reverse">
        {several && (
          <AttachmentRail documents={documents} activeId={activeId} onSelect={onSelect} />
        )}
        <div className="min-h-0 min-w-0 flex-1">
          {reader.status === "ready" ? (
            <reader.module.default
              key={activeId}
              embedded={{ documentId: activeId, actionsSlot }}
            />
          ) : reader.status === "pending" ? (
            <div aria-busy="true" />
          ) : (
            <CodeUnavailable />
          )}
        </div>
      </div>
    </ModalShell>
  );
}
