"use client";

import { useTaxonomyCommands } from "@/features/library/taxonomy";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { CollectionEditReview } from "@/components/collection-edit-review";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { FileText, Loader2, Pencil } from "lucide-react";

import { useQueryClient } from "@tanstack/react-query";

import { getCollectionReadme, uploadCollectionImage } from "@/lib/api";
import { invalidateCachedAsset } from "@/lib/asset-cache";
import { useCollectionReadme } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { Button } from "@/components/ui/button";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { parseApiError } from "@/lib/errors";
import { toast } from "@/lib/toast";
import type { CollectionReadmeRead } from "@/types";
import type { EditingBase } from "@/types/editing";
import { useCollectionReadmeRenderer } from "@/components/use-collection-readme-renderer";

export function CollectionReadme({
  collectionId,
  base,
  canEdit,
  disabled = false,
  hasReadme,
  compact = false,
}: {
  collectionId: number;
  base: EditingBase;
  canEdit: boolean;
  /** Keeps the edit affordance in place, but inert, while the library refreshes. */
  disabled?: boolean;
  /** From `CollectionRead.has_readme`; false skips the request entirely. */
  hasReadme: boolean;
  compact?: boolean;
}) {
  useUiLocale();
  const queryClient = useQueryClient();
  const { setCollectionReadme } = useTaxonomyCommands();
  // Cached per folder, so revisiting one shows its readme with no request. A
  // readme that cannot be read is treated as absent: the folder is still usable.
  const readmeQuery = useCollectionReadme(collectionId, { enabled: hasReadme });
  const readme = readmeQuery.data?.readme ?? null;
  const renderer = useCollectionReadmeRenderer(hasReadme || !!readme);
  const MarkdownView = renderer.data?.MarkdownView;
  const loading = readmeQuery.isLoading;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [draftBase, setDraftBase] = useState(base);
  const [conflict, setConflict] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [overflows, setOverflows] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const editTrigger = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  const focusEditor = useCallback((textarea: HTMLTextAreaElement | null) => {
    textareaRef.current = textarea;
    textarea?.focus();
  }, []);

  // Collapse tall descriptions so a long/technical one doesn't bury the model
  // list. The compact header keeps just one line of prose.
  const clampHeight = compact ? 18 : 192;
  useLayoutEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    const measure = () =>
      setOverflows(el.scrollHeight > clampHeight || el.scrollWidth > el.clientWidth);
    // Measure before paint, then track images that change the prose later.
    measure();
    if (!("ResizeObserver" in window)) return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    if (el.firstElementChild) observer.observe(el.firstElementChild);
    return () => observer.disconnect();
  }, [collectionId, readme, editing, MarkdownView, clampHeight]);

  // Switching collections drops an open edit in the render that first sees the
  // new id — React's "adjust state when a prop changes". The readme itself is
  // keyed by id in the query cache, so it can never show the previous folder's.
  const [shownCollectionId, setShownCollectionId] = useState(collectionId);
  if (shownCollectionId !== collectionId) {
    setShownCollectionId(collectionId);
    setEditing(false);
    setConflict(false);
    setExpanded(false);
  }
  const [shownReadme, setShownReadme] = useState(readme);
  if (shownReadme !== readme) {
    setShownReadme(readme);
    setExpanded(false);
  }

  async function startEdit() {
    if (editing) return;
    let current = hasReadme || readme ? readmeQuery.data : undefined;
    if (hasReadme && !current) {
      const read = await readmeQuery.refetch();
      if (!read.data) {
        toast.error(read.error);
        return;
      }
      current = read.data;
    }
    setDraft(current?.readme ?? "");
    setDraftBase(current ?? base);
    setConflict(false);
    setEditing(true);
  }

  function finishEdit() {
    restoreFocus.current = true;
    setEditing(false);
  }

  // Saving the first description replaces Add with Edit. Resolve the trigger
  // after that render, and leave outside-click focus to the clicked control.
  useLayoutEffect(() => {
    if (editing || !restoreFocus.current) return;
    restoreFocus.current = false;
    editTrigger.current?.focus();
  }, [editing]);

  function publish(latest: CollectionReadmeRead) {
    queryClient.setQueryData<CollectionReadmeRead>(
      queryKeys.collectionReadme(collectionId),
      latest,
    );
  }

  async function save(from: EditingBase = draftBase) {
    setSaving(true);
    try {
      publish(await setCollectionReadme(collectionId, draft.trim() || null, from));
      setConflict(false);
      finishEdit();
    } catch (err) {
      if (parseApiError(err).status === 412) setConflict(true);
      else toast.error(err);
    } finally {
      setSaving(false);
    }
  }

  // Insert markdown at the cursor (or append) — used after an image uploads.
  function insertAtCursor(text: string) {
    const el = textareaRef.current;
    if (!el) {
      setDraft((d) => d + text);
      return;
    }
    const start = el.selectionStart;
    const end = el.selectionEnd;
    setDraft((d) => d.slice(0, start) + text + d.slice(end));
  }

  async function handleFiles(files: FileList | File[]) {
    const images = Array.from(files).filter((f) => f.type.startsWith("image/"));
    if (!images.length) return;
    setUploading(true);
    try {
      for (const file of images) {
        const { url } = await uploadCollectionImage(collectionId, file);
        invalidateCachedAsset(url);
        insertAtCursor(`\n![${file.name}](${url})\n`);
      }
    } catch (err) {
      toast.error(err);
    } finally {
      setUploading(false);
    }
  }

  // Nothing to show and can't edit → render nothing (no empty box).
  if (loading) return null;
  if (renderer.error && readme) throw renderer.error;
  if (!readme && !editing && !canEdit) return null;

  const editor = (
    <div
      className={`${compact ? "collection-description-editor" : ""} min-w-0 basis-full space-y-2`}
    >
      <textarea
        ref={focusEditor}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            void handleFiles(e.clipboardData.files);
          }
        }}
        onDrop={(e) => {
          if (e.dataTransfer.files.length) {
            e.preventDefault();
            void handleFiles(e.dataTransfer.files);
          }
        }}
        rows={compact ? 3 : 8}
        disabled={saving}
        onKeyDown={(event) => {
          if (event.nativeEvent.isComposing || saving || uploading) return;
          if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
            event.preventDefault();
            if (!conflict) void save();
          } else if (event.key === "Escape" && !compact) {
            event.preventDefault();
            event.stopPropagation();
            finishEdit();
          }
        }}
        aria-label={uiText("Description")}
        placeholder={uiText(
          "A short description of this collection. Markdown — paste or drop images.",
        )}
        className={`${compact ? "" : "font-mono"} w-full bg-surface text-on-surface text-sm border border-border rounded px-3 py-2 focus:outline-none focus:ring-2 focus:ring-ring`}
      />
      {conflict && (
        <CollectionEditReview
          busy={saving}
          read={(signal) => getCollectionReadme(collectionId, { signal })}
          show={(latest) => (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap font-sans text-sm wrap-anywhere">
              {latest.readme ?? uiText("None")}
            </pre>
          )}
          onUseLatest={(latest) => {
            publish(latest);
            setDraft(latest.readme ?? "");
            setDraftBase(latest);
            setConflict(false);
          }}
          onSaveDraft={save}
        />
      )}
      <div className="collection-description-actions flex min-w-0 flex-wrap items-center gap-2">
        <Button
          type="button"
          size="sm"
          onClick={() => void save()}
          loading={saving}
          disabled={uploading || conflict}
        >
          {uiText("Save")}
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={finishEdit} disabled={saving}>
          {uiText("Cancel")}
        </Button>
        {uploading && (
          <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
            {uiText(" Uploading image…")}
          </span>
        )}
        <span className="min-w-0 basis-full text-xs text-muted-foreground sm:ml-auto sm:basis-auto">
          {uiText("Markdown · paste or drop images")}
        </span>
      </div>
    </div>
  );

  const reading = (
    <div
      className={`${compact ? "collection-header-readme" : ""} ${readme ? "min-w-0 basis-full" : "min-w-0"}`}
    >
      {readme ? (
        <div
          className={compact && !expanded ? "flex items-start justify-between gap-2" : undefined}
        >
          <div
            ref={contentRef}
            className={
              expanded
                ? "relative"
                : compact
                  ? "collection-readme-clamp min-w-0"
                  : "relative max-h-48 overflow-hidden"
            }
          >
            {MarkdownView && <MarkdownView source={readme} />}
            {overflows && !expanded && !compact && (
              <div className="pointer-events-none absolute inset-x-0 bottom-0 h-12 bg-gradient-to-t from-background to-transparent" />
            )}
          </div>
          <div
            className={
              compact
                ? "flex shrink-0 items-center gap-1"
                : "mt-2 flex flex-wrap items-center gap-2"
            }
          >
            {(overflows || expanded) && (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => setExpanded((value) => !value)}
              >
                {expanded ? uiText("Show less") : uiText("Show more")}
              </Button>
            )}
            {canEdit && (
              <Button
                ref={editTrigger}
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => void startEdit()}
                disabled={disabled}
                data-menu-trigger
                aria-haspopup={compact ? "dialog" : undefined}
                aria-expanded={compact ? editing : undefined}
              >
                <Pencil className="h-3.5 w-3.5" aria-hidden />
                {uiText(" Edit")}
              </Button>
            )}
          </div>
        </div>
      ) : (
        <Button
          ref={editTrigger}
          type="button"
          variant="ghost"
          size="xs"
          onClick={() => void startEdit()}
          disabled={disabled}
          data-menu-trigger
          aria-haspopup={compact ? "dialog" : undefined}
          aria-expanded={compact ? editing : undefined}
          title={compact ? uiText("Add a description") : undefined}
          className={
            compact
              ? "collection-description-empty max-w-full justify-start whitespace-normal text-left"
              : "h-auto min-h-8 max-w-full justify-start whitespace-normal text-left text-muted-foreground"
          }
        >
          {compact ? (
            <>
              <FileText className="size-4 sm:hidden" aria-hidden />
              <span className="max-sm:sr-only">{uiText("Add a description")}</span>
            </>
          ) : (
            <>
              <FileText className="size-3.5 shrink-0" aria-hidden />
              {uiText(" Add a description for this collection")}
            </>
          )}
        </Button>
      )}
    </div>
  );
  if (!compact) return editing ? editor : reading;
  return (
    <DropdownMenu
      open={editing}
      onOpenChange={(open) => {
        if (!saving && !uploading && !conflict) setEditing(open);
      }}
      trigger={reading}
      role="dialog"
      aria-label={uiText("Description")}
      align="start"
      portal
      className={readme ? "library-description min-w-0 basis-full" : "min-w-0"}
      contentClassName="w-xl border border-border bg-popover p-3 text-popover-foreground shadow-lg"
    >
      {editor}
    </DropdownMenu>
  );
}
