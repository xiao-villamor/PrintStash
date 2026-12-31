"use client";

import { translate } from "@/lib/locale";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { type ComponentType, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { createPortal } from "react-dom";
import { ArrowLeft, Download, Loader2 } from "lucide-react";

import { attachmentType, videoMediaType } from "@/lib/attachment-type";
import { printMarkdown } from "@/lib/print-markdown";
import { combineDraft, documentFields } from "@/components/document-editor/draft";
import { DocumentDraftRecovery } from "@/components/document-editor/draft-recovery";
import { LeaveDocumentDialog } from "@/components/document-editor/leave-dialog";
import { MarkdownEditor } from "@/components/document-editor/markdown-editor";
import { DocumentSaveReview } from "@/components/document-editor/save-review";
import {
  useDocumentDraft,
  type EditableDocument,
  type NewDocument,
} from "@/components/document-editor/use-document-draft";
import { useDocumentSave } from "@/components/document-editor/use-document-save";
import { useLeaveGuard } from "@/components/document-editor/use-leave-guard";
import { DocumentVisibilitySelect } from "@/components/document-visibility-select";
import { GuideView } from "@/components/guide-view";
import { getAuthenticatedBlob, uploadDocumentImage } from "@/lib/api";
import { LibraryBackLink } from "@/features/library/navigation";
import { multipartDetailOptions } from "@/features/library/multipart";
import { useAuth } from "@/lib/auth-context";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { Link } from "@/lib/link";
import { toast } from "@/lib/toast";
import { useDocument, useDocumentMutations } from "@/lib/queries/documents";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { TabBar } from "@/components/ui/tabs";
import { PageFailure } from "@/components/page-failure";
import { PdfPreview } from "@/components/pdf-preview";
import { createRequestKeys } from "@/lib/request-key";
import { getSessionVersion } from "@/lib/session-transport";
import { ApiError, parseApiError, userMessage } from "@/lib/errors";
import type { DocumentRead } from "@/types";
import { useLatest } from "@/lib/use-latest";
import NotFound from "./not-found";

type ViewMode = "preview" | "edit";

type BinaryPreview = {
  documentId: number;
  kind: DocumentRead["kind"];
} & ({ state: "pdf"; blob: Blob } | { state: "media"; url: string } | { state: "failed" });

function canEditDoc(doc: EditableDocument | null, isSuper: boolean): boolean {
  if (isSuper) return true;
  return doc?.effective_role === "edit" || doc?.effective_role === "admin";
}

function DocumentActions({
  editHref,
  exporting,
  exportable,
  onExport,
  onDownload,
}: {
  editHref: string | null;
  exporting: boolean;
  exportable: boolean;
  onExport: (() => void) | null;
  onDownload: (() => void) | null;
}) {
  return (
    <>
      {editHref && (
        <Button variant="outline" size="sm" className="pointer-coarse:h-11" asChild>
          <Link href={editHref}>{uiText(" Edit")}</Link>
        </Button>
      )}
      {onExport && (
        <Button
          variant="outline"
          size="sm"
          className="pointer-coarse:h-11"
          onClick={onExport}
          loading={exporting}
          disabled={exporting || !exportable}
          aria-label={uiText("Export as PDF")}
        >
          <Download className="h-4 w-4" aria-hidden />
          <span className="max-sm:hidden">{uiText("Export as PDF")}</span>
        </Button>
      )}
      {onDownload && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="pointer-coarse:h-11"
          onClick={onDownload}
          aria-label={uiText("Download")}
        >
          <Download className="size-4" aria-hidden />
          <span className="max-sm:hidden">{uiText(" Download")}</span>
        </Button>
      )}
    </>
  );
}

export default function DocumentDetailPage({
  pdfViewer: PdfViewer = PdfPreview,
  embedded,
}: {
  pdfViewer?: ComponentType<{ file: Blob }>;
  embedded?: { documentId: number; actionsSlot: HTMLElement | null };
} = {}) {
  const locale = useUiLocale();
  const routeParams = useParams({ strict: false, shouldThrow: false });
  const id = embedded ? String(embedded.documentId) : routeParams?.id;
  const isNew = id === "new";
  const docId = Number(id);
  const { user } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const collectionParam = searchParams.get("c");
  const cidParam = searchParams.get("cid");
  const returnParam = searchParams.get("return");
  const returnQuery = returnParam ? `?${new URLSearchParams({ return: returnParam })}` : "";
  const collectionId = cidParam ? Number(cidParam) : null;
  const modelParam = searchParams.get("modelId");
  const attachmentModelId = modelParam && /^[1-9]\d*$/.test(modelParam) ? Number(modelParam) : null;
  const startEditing = !embedded && searchParams.get("edit") === "1";

  const invalidId = !isNew && (!id || Number.isNaN(docId));

  // New doc: no DB row yet — it exists only in this render until save POSTs it.
  const newDocument = useMemo<NewDocument>(
    () => ({
      id: 0,
      name: translate(locale, "Untitled document"),
      kind: "markdown",
      collection: collectionParam,
      collection_id: collectionId,
      multipart_model_id: null,
      model_id: attachmentModelId,
      model_visibility: collectionId !== null && attachmentModelId === null ? "direct" : null,
      filename: null,
      effective_role: "edit",
      updated_at: "",
      edit_epoch: null,
      edit_version: null,
      body: "",
    }),
    [attachmentModelId, collectionParam, collectionId, locale],
  );

  const documentQuery = useDocument(isNew || invalidId ? null : docId);
  const mutations = useDocumentMutations();
  const [createKeys] = useState(createRequestKeys);
  const [modeChoice, setModeChoice] = useState<{ docId: number; mode: ViewMode } | null>(null);
  const routeRef = useLatest(id);
  const [savingKey, setSavingKey] = useState<number | null>(null);
  const [uploadingKey, setUploadingKey] = useState<number | null>(null);
  const [binaryPreview, setBinaryPreview] = useState<BinaryPreview | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const printableRef = useRef<HTMLDivElement>(null);
  const [printing, setPrinting] = useState(false);

  // Tagging the fetch results with their document id makes every derived value
  // below reset itself when the route moves to another document, so nothing from
  // the previous one survives into this render.
  const place = isNew
    ? `new-${attachmentModelId === null ? `collection-${collectionId ?? "none"}` : `model-${attachmentModelId}`}`
    : `document-${docId}`;
  const draft = useDocumentDraft(user?.id ?? null, place);
  const doc: EditableDocument | null = isNew ? newDocument : (documentQuery.data ?? draft.base);
  const notFound =
    invalidId || (documentQuery.error instanceof ApiError && documentQuery.error.status === 404);
  const docKey = isNew ? 0 : docId;
  const saving = savingKey === docKey;
  const uploading = uploadingKey === docKey;
  const fields = draft.fields ?? (doc && documentFields(doc));
  const draftName = fields?.name ?? "";
  const draftBody = fields?.body ?? "";
  const visibility = fields?.model_visibility;
  const activeBinaryPreview =
    binaryPreview && binaryPreview.documentId === doc?.id && binaryPreview.kind === doc.kind
      ? binaryPreview
      : null;
  // A new document opens in the editor; anything else opens in preview until the
  // reader asks for one or the other.
  const mode: ViewMode =
    modeChoice?.docId === docKey ? modeChoice.mode : isNew || startEditing ? "edit" : "preview";
  const documentSave = useDocumentSave({
    place,
    documentId: docId,
    draft,
    update: mutations.update,
    refetch: documentQuery.refetch,
    onSaved: () => setModeChoice({ docId: docKey, mode: "preview" }),
  });
  const activeRecovery = documentSave.recovery;
  const guard = useLeaveGuard(draft.unsaved, place);
  const accessDenied =
    activeRecovery?.kind === "access" ||
    (documentQuery.error instanceof ApiError &&
      [401, 403, 404].includes(documentQuery.error.status));

  const canEdit = !accessDenied && canEditDoc(doc, !!user?.is_superuser);
  const originSet = useQuery(multipartDetailOptions(doc?.multipart_model_id ?? null)).data;
  const backHref = originSet
    ? `/multipart-models/${originSet.id}`
    : doc?.model_id != null
      ? `/models/${doc.model_id}?tab=documentation`
      : doc?.collection
        ? `/?c=${encodeURIComponent(doc.collection)}&v=docs`
        : "/?v=docs";

  function editDraftBody(next: (current: string) => string) {
    if (doc) draft.edit(doc, ({ body }) => ({ body: next(body) }));
  }

  const isImage = doc !== null && attachmentType(doc) === "image";
  const videoType = doc?.kind === "other" ? videoMediaType(doc.filename) : null;

  const previewDocumentId = doc?.id;
  const previewDocumentKind = doc?.kind;

  // Use the same authenticated download for protected previews regardless of
  // storage provider or whether this session uses a bearer token.
  useEffect(() => {
    if (
      accessDenied ||
      previewDocumentId === undefined ||
      previewDocumentKind === undefined ||
      (previewDocumentKind !== "pdf" && !isImage && !videoType)
    )
      return;
    const controller = new AbortController();
    let alive = true;
    let url: string | null = null;
    const identity = { documentId: previewDocumentId, kind: previewDocumentKind };
    getAuthenticatedBlob(`/api/v1/documents/${previewDocumentId}/file`, controller.signal)
      .then((blob) => {
        if (!alive) return;
        if (previewDocumentKind === "pdf") {
          setBinaryPreview({ ...identity, state: "pdf", blob });
        } else {
          // Documents stored as "other" are served as octet-stream. Only label
          // recognized video extensions for the native media decoder.
          url = URL.createObjectURL(videoType ? blob.slice(0, blob.size, videoType) : blob);
          setBinaryPreview({ ...identity, state: "media", url });
        }
      })
      .catch(() => {
        if (alive && !controller.signal.aborted) setBinaryPreview({ ...identity, state: "failed" });
      });
    return () => {
      alive = false;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
      setBinaryPreview((current) => (current?.documentId === previewDocumentId ? null : current));
    };
  }, [previewDocumentId, previewDocumentKind, isImage, videoType, accessDenied, previewAttempt]);

  function insertAtCursor(text: string) {
    const el = textareaRef.current;
    if (!el) {
      editDraftBody((b) => b + text);
      return;
    }
    const { selectionStart: s, selectionEnd: e } = el;
    editDraftBody((b) => b.slice(0, s) + text + b.slice(e));
  }

  async function handleImages(files: FileList | File[]) {
    const images = Array.from(files).filter((f) => f.type.startsWith("image/"));
    if (!images.length || !doc || !canEdit || activeRecovery) return;
    if (isNew) {
      toast.error(uiText("Save the document before adding images."));
      return;
    }
    const session = getSessionVersion();
    const route = id;
    setUploadingKey(docKey);
    try {
      for (const file of images) {
        const { url } = await uploadDocumentImage(doc.id, file);
        if (getSessionVersion() !== session || routeRef.current !== route) return;
        insertAtCursor(`\n![${file.name}](${url})\n`);
      }
    } catch (err) {
      if (getSessionVersion() === session && routeRef.current === route) toast.error(err);
    } finally {
      if (getSessionVersion() === session && routeRef.current === route) setUploadingKey(null);
    }
  }

  async function create(leaving: boolean): Promise<boolean> {
    const session = getSessionVersion();
    const route = id;
    const payload = {
      name: draftName.trim() || uiText("Untitled document"),
      collection_id: attachmentModelId === null ? collectionId : null,
      model_id: attachmentModelId ?? undefined,
      body: draftBody,
      model_visibility: visibility ?? undefined,
    };
    try {
      const created = await mutations.create.mutateAsync({
        session,
        payload,
        key: createKeys.keyFor(JSON.stringify([session, payload])),
      });
      createKeys.settle();
      if (getSessionVersion() !== session || routeRef.current !== route) return false;
      draft.clear();
      if (leaving) return true;
      guard.release();
      setModeChoice({ docId: created.id, mode: "edit" });
      router.replace(`/documents/${created.id}${returnQuery}`);
      return true;
    } catch (err) {
      if (parseApiError(err).code === "document_request_conflict") createKeys.settle();
      if (getSessionVersion() === session && routeRef.current === route) toast.error(err);
      return false;
    }
  }

  async function submit(send: () => Promise<boolean>): Promise<boolean> {
    if (!canEdit || uploading || saving) return false;
    const session = getSessionVersion();
    const route = id;
    setSavingKey(docKey);
    try {
      return await send();
    } finally {
      if (getSessionVersion() === session && routeRef.current === route) setSavingKey(null);
    }
  }

  function save(leaving = false): Promise<boolean> {
    return submit(async () => {
      if (isNew) return create(leaving);
      const base = draft.base ?? doc;
      if (!fields || !base || activeRecovery) return false;
      if (base.edit_epoch === null) throw new Error("Existing document has no editing base");
      return documentSave.send(base, fields);
    });
  }

  async function saveAndLeave() {
    if (await save(true)) guard.leave();
    else guard.stay();
  }

  function discardAndLeave() {
    draft.clear();
    documentSave.closeReview();
    guard.leave();
  }

  async function exportPdf() {
    if (!doc || !printableRef.current) return;
    setPrinting(true);
    try {
      await printMarkdown(draftName.trim() || doc.name, printableRef.current);
    } catch (error) {
      toast.error(error);
    } finally {
      setPrinting(false);
    }
  }

  async function downloadFile() {
    if (!doc) return;
    try {
      const blob = await getAuthenticatedBlob(`/api/v1/documents/${doc.id}/file`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = doc.filename ?? doc.name;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(err);
    }
  }

  // During a setup check the hidden editor can outlive its route match.
  if (!embedded && !routeParams) return null;
  if (notFound && !draft.fields) return <NotFound />;
  if (accessDenied && !draft.fields) {
    return (
      <PageFailure
        kind={
          documentQuery.error instanceof ApiError && documentQuery.error.status === 401
            ? "authentication"
            : "forbidden"
        }
        description={userMessage(documentQuery.error)}
      />
    );
  }
  if (documentQuery.isError && !doc && !isNew) {
    return (
      <PageFailure
        kind={
          documentQuery.error instanceof ApiError &&
          documentQuery.error.code === "network_unreachable"
            ? "offline"
            : "unavailable"
        }
        description={userMessage(documentQuery.error)}
        onRetry={() => void documentQuery.refetch()}
        retrying={documentQuery.isFetching}
      />
    );
  }
  if (!doc) {
    return (
      <div
        className={embedded ? "h-full bg-background" : "min-h-screen bg-background"}
        aria-busy="true"
      />
    );
  }

  const isMarkdown = doc.kind === "markdown";
  const editableFile = !isMarkdown && visibility != null && !embedded;
  const editing = (isMarkdown || editableFile) && mode === "edit";
  const hasMediaPreview = doc.kind === "pdf" || isImage || videoType !== null;
  const latest = documentQuery.data;
  const review = activeRecovery?.kind === "access" ? null : activeRecovery;
  const unsaved = isNew || draft.unsaved;
  const canSave = canEdit && !uploading && !saving;

  const actions = !accessDenied && (
    <DocumentActions
      editHref={embedded && isMarkdown && canEdit ? `/documents/${doc.id}?edit=1` : null}
      exporting={printing}
      onExport={isMarkdown && mode === "preview" ? () => void exportPdf() : null}
      exportable={!!draftBody}
      onDownload={isMarkdown ? null : () => void downloadFile()}
    />
  );

  return (
    <div className="@container/document flex h-full flex-col overflow-y-auto bg-background">
      {documentQuery.isError && !accessDenied && !activeRecovery && (
        <div role="alert" className="p-4 text-sm text-destructive">
          <p>{userMessage(documentQuery.error)}</p>
          <Button variant="outline" onClick={() => void documentQuery.refetch()}>
            {uiText("Retry")}
          </Button>
        </div>
      )}
      {accessDenied && draft.fields && (
        <div role="alert" className="p-4 text-sm text-destructive">
          {uiText("documents.accessChanged")}
        </div>
      )}
      {draft.owner &&
        !embedded &&
        canEdit &&
        !draft.unsaved &&
        !activeRecovery &&
        (doc.kind === "markdown" || visibility != null) && (
          <DocumentDraftRecovery
            key={`${draft.owner.userId}-${place}`}
            owner={draft.owner}
            document={doc}
            editorKey={draft.editorKey}
            onRecover={(stored) => {
              draft.recover(doc, stored);
              setModeChoice({ docId: docKey, mode: "edit" });
            }}
          />
        )}
      {review && draft.base && fields && (
        <DocumentSaveReview
          reason={uiText(
            review.kind === "conflict" ? "documents.conflict" : "documents.saveUncertain",
          )}
          read={
            review.read === "failed"
              ? {
                  state: "failed",
                  error: documentQuery.error,
                  retry: () => documentSave.retryReview(),
                }
              : review.read === "ready" && latest
                ? { state: "ready", saved: documentFields(latest) }
                : { state: "loading" }
          }
          draft={fields}
          conflicts={
            latest
              ? combineDraft(documentFields(draft.base), fields, documentFields(latest)).conflicts
              : []
          }
          busy={saving}
          canSave={canSave}
          onSaveMine={() => {
            if (latest) void submit(() => documentSave.saveMine(latest));
          }}
          onUseSaved={() => {
            if (latest) documentSave.takeSaved(latest);
          }}
          onKeepEditing={documentSave.closeReview}
        />
      )}
      <LeaveDocumentDialog
        open={guard.held}
        name={draftName.trim() || doc.name}
        saving={saving}
        canSave={canSave && !activeRecovery}
        onSave={() => void saveAndLeave()}
        onDiscard={discardAndLeave}
        onStay={guard.stay}
      />
      <div
        className={
          embedded
            ? "flex min-h-0 flex-1 flex-col overflow-hidden bg-card"
            : `mx-4 my-4 flex min-h-0 flex-1 flex-col overflow-y-auto rounded-lg border border-border bg-card sm:mx-6 lg:mx-auto lg:w-[calc(100%-3rem)] ${hasMediaPreview ? "lg:max-w-448" : isMarkdown ? "lg:max-w-384" : "lg:max-w-5xl"}`
        }
      >
        {embedded ? (
          embedded.actionsSlot && createPortal(actions, embedded.actionsSlot)
        ) : (
          <header className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-border bg-surface-container-low px-4 py-3">
            <LibraryBackLink
              href={backHref}
              className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
            >
              <ArrowLeft className="w-4 h-4" />
              {uiText(
                returnParam !== null || (!originSet && doc.model_id === null)
                  ? " Back"
                  : originSet
                    ? "build.backToSet"
                    : "Back to model",
              )}
            </LibraryBackLink>
            {editing ? (
              <Input
                type="text"
                aria-label={uiText("documents.name")}
                readOnly={accessDenied || !!activeRecovery}
                disabled={saving}
                value={draftName}
                onChange={(e) => {
                  const name = e.target.value;
                  draft.edit(doc, () => ({ name }));
                }}
                className="min-w-40 flex-1 text-base font-semibold"
              />
            ) : (
              <h1 className="min-w-0 flex-1 basis-40 wrap-anywhere text-2xl font-semibold leading-tight text-foreground">
                {draftName.trim() || doc.name}
              </h1>
            )}

            {editing && visibility != null && (
              <DocumentVisibilitySelect
                label={uiText("documents.showIn")}
                value={visibility}
                onChange={(choice) => draft.edit(doc, () => ({ model_visibility: choice }))}
                disabled={saving || !canEdit || !!activeRecovery}
              />
            )}
            {editableFile && canEdit && (
              <Button
                variant="outline"
                size="sm"
                disabled={saving || !!activeRecovery}
                onClick={() => {
                  if (editing) draft.clear();
                  else draft.edit(doc, () => ({}));
                  setModeChoice({ docId: docKey, mode: editing ? "preview" : "edit" });
                }}
              >
                {uiText(editing ? "Cancel" : "Edit")}
              </Button>
            )}
            {isMarkdown && canEdit && (
              <TabBar<ViewMode>
                variant="framed"
                tabs={[
                  { key: "edit", label: uiText("Edit") },
                  { key: "preview", label: uiText("Preview") },
                ]}
                active={mode}
                onChange={(next) => {
                  if (next === "edit") draft.edit(doc, () => ({}));
                  setModeChoice({ docId: docKey, mode: next });
                }}
              />
            )}
            {editing && !canEdit && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setModeChoice({ docId: docKey, mode: "preview" })}
              >
                {uiText("Preview")}
              </Button>
            )}
            {!editing && unsaved && (
              <span className="text-xs text-muted-foreground">{uiText("Unsaved changes")}</span>
            )}
            {(editing || unsaved) && (
              <Button
                type="button"
                size="sm"
                onClick={() => void save()}
                loading={saving}
                disabled={!canSave || !!activeRecovery}
              >
                {uiText("Save")}
              </Button>
            )}
            {actions}
          </header>
        )}

        <div
          role={!embedded && isMarkdown && canEdit ? "tabpanel" : undefined}
          aria-label={
            !embedded && isMarkdown && canEdit ? uiText(editing ? "Edit" : "Preview") : undefined
          }
          className={
            editing || hasMediaPreview
              ? "flex min-h-52 flex-1 flex-col"
              : "min-h-32 flex-1 overflow-auto px-4 py-5 sm:px-6 md:pb-6"
          }
        >
          {/* Markdown: edit or preview */}
          {isMarkdown &&
            (mode === "edit" ? (
              <>
                <MarkdownEditor
                  source={draftBody}
                  textareaRef={textareaRef}
                  readOnly={accessDenied || !!activeRecovery}
                  disabled={saving}
                  onChange={(body) => draft.edit(doc, () => ({ body }))}
                  onFiles={(files) => void handleImages(files)}
                />
                <div className="flex shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-t border-border bg-surface-container-low px-4 py-2 text-xs text-muted-foreground">
                  {uploading ? (
                    <span className="flex items-center gap-1.5">
                      <Loader2 className="w-4 h-4 animate-spin" />
                      {uiText(" Uploading image…")}
                    </span>
                  ) : (
                    uiText("Markdown · paste or drop images to embed")
                  )}
                  {draft.refused && <span role="status">{uiText("documents.draftNotKept")}</span>}
                  {unsaved && <span>{uiText("Unsaved changes")}</span>}
                </div>
              </>
            ) : draftBody ? (
              <div ref={printableRef} className="mx-auto w-full max-w-3xl px-1 sm:px-4">
                <GuideView source={draftBody} />
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">{uiText("This document is empty.")}</p>
            ))}

          {!accessDenied &&
            hasMediaPreview &&
            (activeBinaryPreview?.state === "failed" ? (
              <div
                role="alert"
                className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center text-sm text-muted-foreground"
              >
                <p>{uiText("This file could not be previewed. Use Download to open it.")}</p>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setPreviewAttempt((attempt) => attempt + 1)}
                >
                  {uiText("Retry")}
                </Button>
              </div>
            ) : activeBinaryPreview?.state === "pdf" ? (
              <PdfViewer file={activeBinaryPreview.blob} />
            ) : activeBinaryPreview?.state === "media" ? (
              <div className="flex min-h-0 flex-1 items-center justify-center p-4 sm:p-6">
                {videoType ? (
                  <video
                    src={activeBinaryPreview.url}
                    aria-label={doc.name}
                    controls
                    playsInline
                    tabIndex={0}
                    className="h-full w-full rounded-md bg-muted object-contain focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
                    onError={() =>
                      setBinaryPreview({ documentId: doc.id, kind: doc.kind, state: "failed" })
                    }
                  />
                ) : (
                  <img
                    src={activeBinaryPreview.url}
                    alt={doc.name}
                    className="fade-in max-h-full max-w-full rounded-lg border border-border object-contain"
                    onError={() =>
                      setBinaryPreview({ documentId: doc.id, kind: doc.kind, state: "failed" })
                    }
                  />
                )}
              </div>
            ) : (
              <div
                role="status"
                className="library-loading-placeholder flex flex-1 items-center justify-center gap-2 text-sm text-muted-foreground"
              >
                <Loader2 className="size-5 animate-spin" aria-hidden />
                {uiText("Loading…")}
              </div>
            ))}

          {/* Other binary: download only */}
          {!accessDenied && doc.kind === "other" && !hasMediaPreview && (
            <p className="text-sm text-muted-foreground">
              {doc.filename ?? uiText("File")}
              {uiText(" — use Download to open it.")}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
