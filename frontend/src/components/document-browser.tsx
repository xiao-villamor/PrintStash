"use client";

import { EmptyState } from "@/components/ui/empty-state";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useId, useRef, useState } from "react";
import { FileText, FileType2, Loader2 } from "lucide-react";

import { DocumentVisibilitySelect } from "@/components/document-visibility-select";
import { DeleteDocumentModal } from "@/components/delete-document-modal";
import { useDocuments } from "@/lib/queries/documents";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { userMessage } from "@/lib/errors";
import { useRouter } from "@/lib/navigation";
import { Link } from "@/lib/link";
import { parseApiInstant, timeAgoShort } from "@/lib/format";
import { useDocumentUploads } from "@/lib/use-document-uploads";
import { useSettledInput } from "@/lib/use-settled-input";
import type {
  DocumentKind,
  DocumentListItem,
  DocumentVisibility,
  LibraryScopeChoice,
} from "@/types";

function KindIcon({ kind }: { kind: DocumentKind }) {
  useUiLocale();
  if (kind === "pdf") return <FileType2 className="h-4 w-4 text-muted-foreground" />;
  if (kind === "markdown") return <FileText className="h-4 w-4 text-muted-foreground" />;
  return <FileText className="h-4 w-4 text-muted-foreground" />;
}

function canEditItem(doc: DocumentListItem): boolean {
  return doc.effective_role === "edit" || doc.effective_role === "admin";
}

function CollectionUpload({ collectionId }: { collectionId: number | null }) {
  const router = useRouter();
  const uploadLabel = uiText("Upload file");
  const [visibility, setVisibility] = useState<DocumentVisibility>("direct");
  const fileRef = useRef<HTMLInputElement>(null);
  const { uploadFiles, progress } = useDocumentUploads(
    { collectionId, modelVisibility: collectionId == null ? undefined : visibility },
    (document) => {
      router.push(`/documents/${document.id}`);
      return false;
    },
  );
  const busy = progress !== null;

  function onFilePicked(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files ?? []);
    event.currentTarget.value = "";
    void uploadFiles(files);
  }

  return (
    <>
      {collectionId != null && (
        <DocumentVisibilitySelect
          label={uiText("documents.showUpload")}
          value={visibility}
          onChange={setVisibility}
          disabled={busy}
        />
      )}
      <Button
        variant="outline"
        size="xs"
        onClick={() => fileRef.current?.click()}
        disabled={busy}
        loading={busy}
      >
        {uploadLabel}
      </Button>
      <input
        ref={fileRef}
        type="file"
        aria-label={uploadLabel}
        onChange={onFilePicked}
        className="hidden"
      />
    </>
  );
}

function DocumentNameFilter({ q, onChange }: { q: string; onChange: (q: string) => void }) {
  const [value, setValue] = useSettledInput(q, onChange);
  return (
    <Input
      type="search"
      value={value}
      onChange={(event) => setValue(event.target.value)}
      maxLength={512}
      aria-label={uiText("documents.filter")}
      placeholder={uiText("documents.filter")}
      className="h-8 min-w-48 flex-1 text-xs"
    />
  );
}

function DocumentRow({
  doc,
  href,
  listedFrom,
  onDelete,
}: {
  doc: DocumentListItem;
  href: string;
  listedFrom: string | null;
  onDelete: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 py-3 sm:px-5">
      <Link
        href={href}
        className="flex min-w-0 flex-1 basis-48 items-center gap-3 hover:text-primary"
      >
        <span
          className="flex size-7 shrink-0 items-center justify-center bg-muted/70"
          aria-hidden="true"
        >
          <KindIcon kind={doc.kind} />
        </span>
        <div className="min-w-0">
          <div className="break-words text-sm font-medium text-foreground">{doc.name}</div>
          <div className="mt-1 break-words text-xs text-muted-foreground">
            {doc.collection !== listedFrom && doc.collection ? `${doc.collection} · ` : ""}
            {doc.kind}
            {" · "}
            {timeAgoShort(parseApiInstant(doc.updated_at)?.toISOString() ?? doc.updated_at)}
          </div>
        </div>
      </Link>
      <div className="flex shrink-0 items-center gap-3">
        <Button variant="outline" size="xs" asChild>
          <Link href={href}>{uiText("Open")}</Link>
        </Button>
        {canEditItem(doc) && (
          <Button
            variant="outline"
            size="xs"
            onClick={onDelete}
            title={uiText("Delete document")}
            className="text-destructive"
          >
            {uiText("Delete document")}
          </Button>
        )}
      </div>
    </div>
  );
}

export function DocumentBrowser({
  collectionId,
  collectionPath,
  canCreate,
  filter,
  returnHref,
  onQueryChange,
  onScopeChange,
}: {
  canCreate: boolean;
  collectionId: number | null;
  collectionPath: string | null;
  filter: { q: string | null; scope: LibraryScopeChoice };
  returnHref: string;
  onQueryChange: (q: string) => void;
  onScopeChange: (scope: LibraryScopeChoice) => void;
}) {
  useUiLocale();
  const router = useRouter();
  const headingId = useId();
  const documents = useDocuments({
    kind: "collection",
    collection: collectionPath,
    direct: filter.scope === "here",
    q: filter.q,
  });
  const [deleteTarget, setDeleteTarget] = useState<DocumentListItem | null>(null);
  const docs = documents.data ?? [];

  function openHref(doc: DocumentListItem): string {
    return `/documents/${doc.id}?${new URLSearchParams({ return: returnHref })}`;
  }

  function newMarkdown() {
    // No DB row until the user saves — open the editor on the "new" route.
    const params = new URLSearchParams();
    if (collectionId != null) params.set("cid", String(collectionId));
    if (collectionPath) params.set("c", collectionPath);
    params.set("return", returnHref);
    router.push(`/documents/new?${params}`);
  }

  return (
    <>
      <DeleteDocumentModal document={deleteTarget} onClose={() => setDeleteTarget(null)} />
      <section
        aria-labelledby={headingId}
        className="mx-4 my-5 shrink-0 overflow-hidden rounded-lg border border-border bg-card sm:mx-6"
      >
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border p-4 sm:px-5">
          <div className="flex min-w-0 items-start gap-3">
            <div>
              <h2 id={headingId} className="text-sm font-semibold">
                {uiText("Documents")}
              </h2>
              <p className="mt-1 text-xs text-muted-foreground">
                {uiText("Guides, notes and files in this collection.")}
              </p>
            </div>
          </div>
          {canCreate && (
            <div className="flex flex-wrap items-center gap-2">
              <CollectionUpload key={collectionId ?? "root"} collectionId={collectionId} />
              <Button size="xs" onClick={newMarkdown}>
                {uiText("New document")}
              </Button>
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3 sm:px-5">
          <DocumentNameFilter q={filter.q ?? ""} onChange={onQueryChange} />
          <select
            aria-label={uiText("Subfolders")}
            className="h-8 w-40 max-w-full px-2 text-xs text-foreground"
            value={filter.scope}
            onChange={(event) => onScopeChange(event.target.value === "here" ? "here" : "all")}
          >
            <option value="all">{uiText("With subfolders")}</option>
            <option value="here">{uiText("This folder only")}</option>
          </select>
        </div>
        {documents.isError ? (
          <div role="alert" className="p-5 text-sm text-destructive">
            <p>{userMessage(documents.error)}</p>
            <Button variant="outline" onClick={() => void documents.refetch()}>
              {uiText("Retry")}
            </Button>
          </div>
        ) : documents.isPending ? (
          <div className="flex items-center justify-center py-16 text-muted-foreground">
            <Loader2 className="w-5 h-5 animate-spin" />
          </div>
        ) : docs.length === 0 && filter.q ? (
          <EmptyState icon={FileText} title={uiText("documents.noneMatch")} />
        ) : docs.length === 0 ? (
          <EmptyState
            icon={FileText}
            title={uiText("No documents here yet.")}
            description={
              canCreate
                ? uiText(
                    "Create a markdown doc or upload any file, including spreadsheets and resin slices.",
                  )
                : undefined
            }
          />
        ) : (
          <div className="divide-y divide-border">
            {docs.map((doc) => (
              <DocumentRow
                key={doc.id}
                doc={doc}
                href={openHref(doc)}
                listedFrom={collectionPath}
                onDelete={() => setDeleteTarget(doc)}
              />
            ))}
          </div>
        )}
      </section>
    </>
  );
}
