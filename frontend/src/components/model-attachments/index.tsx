import { Loader2 } from "lucide-react";
import { useId, useRef, useState } from "react";

import { DeleteDocumentModal } from "@/components/delete-document-modal";
import { AddAttachmentMenu } from "@/components/model-attachments/add-attachment-menu";
import { DocumentRows, PhotoGrid } from "@/components/model-attachments/attachment-list";
import { AttachmentViewer } from "@/components/model-attachments/attachment-viewer";
import { AttachmentsDropzone } from "@/components/model-attachments/attachments-dropzone";
import { Button } from "@/components/ui/button";
import { MODEL_DOCUMENT_PAGE_SIZE } from "@/lib/api/documents";
import { attachmentType } from "@/lib/attachment-type";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useRouter } from "@/lib/navigation";
import { useDocuments } from "@/lib/queries/documents";
import { useDocumentUploads } from "@/lib/use-document-uploads";
import { useFileDrop } from "@/lib/use-file-drop";
import type { DocumentListItem } from "@/types";

function AttachmentGroups({
  files,
  photos,
  onOpen,
  onDelete,
}: {
  files: readonly DocumentListItem[];
  photos: readonly DocumentListItem[];
  onOpen: (id: number) => void;
  onDelete: (document: DocumentListItem) => void;
}) {
  const headed = files.length > 0 && photos.length > 0;
  const heading = (label: string) =>
    headed && <h3 className="mb-2 text-sm font-medium">{label}</h3>;
  return (
    <div className="space-y-6">
      {files.length > 0 && (
        <div>
          {heading(uiText("Documents"))}
          <DocumentRows documents={files} onOpen={onOpen} onDelete={onDelete} />
        </div>
      )}
      {photos.length > 0 && (
        <div>
          {heading(uiText("documents.photos"))}
          <PhotoGrid documents={photos} onOpen={onOpen} onDelete={onDelete} />
        </div>
      )}
    </div>
  );
}

/** The guides, photos and files kept with a Model: added, browsed and read in place. */
export function ModelAttachments({ modelId, canCreate }: { modelId: number; canCreate: boolean }) {
  useUiLocale();
  const router = useRouter();
  const headingId = useId();
  const picker = useRef<HTMLInputElement>(null);
  const [offset, setOffset] = useState(0);
  const [reading, setReading] = useState<{ id: number; open: boolean } | null>(null);
  const [deleting, setDeleting] = useState<DocumentListItem | null>(null);
  const documents = useDocuments({ kind: "model", id: modelId, offset });
  const { uploadFiles, progress } = useDocumentUploads({ modelId }, () => {
    setOffset(0);
    return true;
  });
  const busy = progress !== null;
  const { dragging, handlers } = useFileDrop({
    enabled: canCreate && !busy,
    onFiles: (files) => void uploadFiles(files),
  });

  const items = documents.data ?? [];
  const more = items.length > MODEL_DOCUMENT_PAGE_SIZE;
  const listed = more ? items.slice(0, MODEL_DOCUMENT_PAGE_SIZE) : items;
  const photos = listed.filter((document) => attachmentType(document) === "image");
  const files = listed.filter((document) => attachmentType(document) !== "image");
  const empty = documents.isSuccess && listed.length === 0;
  const pick = () => picker.current?.click();

  return (
    <section
      aria-labelledby={headingId}
      className="relative min-w-0"
      {...(canCreate ? handlers : undefined)}
    >
      <div className="mb-4 flex min-h-8 flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h2 id={headingId} className="text-sm font-medium text-muted-foreground">
          {uiText("Attachments")} · {listed.length}
          {more ? "+" : ""}
        </h2>
        {canCreate && (
          <>
            <AddAttachmentMenu
              busy={busy}
              onAttach={pick}
              onWrite={() => router.push(`/documents/new?modelId=${modelId}`)}
            />
            <input
              ref={picker}
              type="file"
              multiple
              aria-label={uiText("Attach file")}
              onChange={(event) => {
                const picked = Array.from(event.currentTarget.files ?? []);
                event.currentTarget.value = "";
                void uploadFiles(picked);
              }}
              className="hidden"
            />
          </>
        )}
      </div>
      <p role="status" className="text-sm text-muted-foreground not-empty:mb-3">
        {progress && progress.count > 1 && uiText("documents.uploading", progress)}
      </p>

      {documents.isError ? (
        <div role="alert" className="space-y-3 text-sm text-destructive">
          <p>{userMessage(documents.error)}</p>
          <Button variant="outline" size="sm" onClick={() => void documents.refetch()}>
            {uiText("Retry")}
          </Button>
        </div>
      ) : documents.isPending ? (
        <div className="flex justify-center py-16 text-muted-foreground" aria-busy="true">
          <Loader2 className="size-5 animate-spin" aria-hidden />
        </div>
      ) : empty && canCreate ? (
        <AttachmentsDropzone busy={busy} dragging={dragging} onPick={pick} />
      ) : empty ? (
        <p className="text-sm text-muted-foreground">{uiText("No attachments yet.")}</p>
      ) : (
        <AttachmentGroups
          files={files}
          photos={photos}
          onOpen={(id) => setReading({ id, open: true })}
          onDelete={setDeleting}
        />
      )}
      {dragging && !empty && (
        <div className="pointer-events-none absolute -inset-2 z-10 flex items-start justify-center rounded-lg border border-dashed border-primary bg-background/80 pt-16 text-sm font-medium">
          {uiText("Drop files to attach")}
        </div>
      )}
      {(offset > 0 || more) && (
        <div className="mt-4 flex justify-end gap-2">
          <Button
            variant="outline"
            size="xs"
            disabled={offset === 0}
            onClick={() => setOffset(offset - MODEL_DOCUMENT_PAGE_SIZE)}
          >
            {uiText("Previous")}
          </Button>
          <Button
            variant="outline"
            size="xs"
            disabled={!more}
            onClick={() => setOffset(offset + MODEL_DOCUMENT_PAGE_SIZE)}
          >
            {uiText("Next")}
          </Button>
        </div>
      )}
      {reading && (
        <AttachmentViewer
          documents={[...files, ...photos]}
          activeId={reading.id}
          open={reading.open}
          onSelect={(id) => setReading({ id, open: true })}
          onClose={() => setReading({ ...reading, open: false })}
        />
      )}
      <DeleteDocumentModal document={deleting} onClose={() => setDeleting(null)} />
    </section>
  );
}
