import { useEffect, useRef, type RefObject } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import { ModelDescriptionEditor } from "./model-description";
import { ModelMetadataFields } from "./model-metadata-fields";
import type { useModelEdit } from "./use-model-edit";

type ModelEditor = ReturnType<typeof useModelEdit>;

/** The details drawer and the review of a newer version that a save ran into. */
export function ModelEditDialogs({ editor }: { editor: ModelEditor }) {
  const {
    canEditModel,
    saving,
    editProblem,
    cancelEdit,
    saveEdit,
    editReason,
    invalidEdit,
    review,
  } = editor;
  const reviewedModel = review.latest;
  const addingSource = editor.mode === "source";
  const addingDescription = editor.mode === "description";
  const editing = editor.open && editor.mode !== "name";
  const nameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editing) {
      nameInput.current?.focus();
      nameInput.current?.select();
    }
  }, [editing]);
  return (
    <>
      <LatestVersionReview editor={editor} />
      <Modal
        open={editing && reviewedModel === null}
        onClose={() => {
          if (!saving) cancelEdit();
        }}
        title={uiText(
          addingDescription
            ? "modelDetail.addDescription"
            : addingSource
              ? "Add source"
              : "Edit Model details",
        )}
        className={
          editor.mode === "details"
            ? "absolute inset-y-0 right-0 h-dvh max-h-none max-w-[680px] rounded-none"
            : undefined
        }
        bodyClassName="flex-1"
        footer={
          <>
            {editReason && (
              <p
                id="edit-save-reason"
                className="mr-auto self-center text-xs text-muted-foreground"
              >
                {editReason}
              </p>
            )}
            <Button variant="outline" onClick={cancelEdit} disabled={saving}>
              {uiText("Cancel")}
            </Button>
            <Button
              aria-describedby={editReason ? "edit-save-reason" : undefined}
              onClick={() => void saveEdit()}
              loading={saving}
              disabled={invalidEdit || editProblem !== null || !canEditModel}
            >
              {uiText("Save changes")}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {editing && editProblem && (
            <div role="alert" className="border-b border-border bg-muted px-4 py-3 text-sm">
              <p>
                {uiText(
                  editProblem === "conflict" ? "library.editConflict" : "library.saveUnconfirmed",
                )}
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void review.load()}
                loading={review.pending}
              >
                {uiText("library.reviewLatest")}
              </Button>
            </div>
          )}

          <EditFields editor={editor} nameInput={nameInput} />
        </div>
      </Modal>
    </>
  );
}

function LatestVersionReview({ editor }: { editor: ModelEditor }) {
  const { saving, saveEdit, review } = editor;
  const reviewedModel = review.latest;
  const editing = editor.open && editor.mode !== "name";
  return (
    <Modal
      open={editing && reviewedModel !== null}
      onClose={review.keepDraft}
      dismissible={!saving}
      title={uiText("library.latestVersion")}
    >
      {reviewedModel && (
        <div className="space-y-4">
          <dl className="space-y-2">
            <dt className="font-semibold">{uiText("Name")}</dt>
            <dd>{reviewedModel.name}</dd>
            <dt className="font-semibold">{uiText("Description")}</dt>
            <dd className="whitespace-pre-wrap">{reviewedModel.description ?? "—"}</dd>
            <dt className="font-semibold">{uiText("Collection")}</dt>
            <dd>{reviewedModel.collection_label ?? "—"}</dd>
            <dt className="font-semibold">{uiText("Tags")}</dt>
            <dd>{reviewedModel.tags.join(", ") || "—"}</dd>
            <dt className="font-semibold">{uiText("Source URL")}</dt>
            <dd>{reviewedModel.source_url ?? "—"}</dd>
          </dl>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={saving} onClick={review.keepDraft}>
              {uiText("library.keepDraft")}
            </Button>
            <Button variant="outline" disabled={saving} onClick={review.adopt}>
              {uiText("library.useLatest")}
            </Button>
            <Button loading={saving} disabled={!review.canRetry} onClick={() => void saveEdit()}>
              {uiText("library.retryDraft")}
            </Button>
          </div>
        </div>
      )}
    </Modal>
  );
}

function EditFields({
  editor,
  nameInput,
}: {
  editor: ModelEditor;
  nameInput: RefObject<HTMLInputElement | null>;
}) {
  const { saving, editName, setEditName, sourceUrlInvalid, modelMetadataEditor, cover } = editor;
  const addingSource = editor.mode === "source";
  const addingDescription = editor.mode === "description";
  return (
    <>
      {addingDescription ? (
        <ModelDescriptionEditor
          standalone
          description={modelMetadataEditor.description}
          onChange={modelMetadataEditor.setDescription}
        />
      ) : addingSource ? (
        <div className="space-y-1.5">
          <label className="block space-y-1.5 text-sm font-medium">
            {uiText("Source link")}
            <Input
              type="url"
              value={modelMetadataEditor.sourceUrl}
              placeholder="https://www.printables.com/model/..."
              onChange={(event) => modelMetadataEditor.setSourceUrl(event.target.value)}
              disabled={saving}
              aria-invalid={sourceUrlInvalid ? true : undefined}
              aria-describedby={sourceUrlInvalid ? "source-link-error" : undefined}
            />
          </label>
          {sourceUrlInvalid && (
            <p id="source-link-error" role="alert" className="text-xs text-destructive">
              {uiText("Enter a link starting with https://")}
            </p>
          )}
          <p className="text-sm text-muted-foreground">
            {uiText(
              "PrintStash reads the title, creator and license from the page. Nothing in this Model changes until you save.",
            )}
          </p>
        </div>
      ) : (
        <>
          <label className="block space-y-1.5 text-sm font-medium">
            {uiText("Name")}
            <Input
              ref={nameInput}
              required
              value={editName}
              onChange={(event) => setEditName(event.target.value)}
              aria-invalid={!editName.trim()}
              aria-describedby={!editName.trim() ? "model-name-error" : undefined}
              disabled={saving}
            />
          </label>
          {!editName.trim() && (
            <p id="model-name-error" className="text-sm text-destructive">
              {uiText("Model name is required.")}
            </p>
          )}
          <div className="space-y-1.5">
            <span className="block text-sm font-medium">{uiText("Cover")}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={saving}
              aria-describedby="model-cover-saves-separately"
              onClick={cover.show}
            >
              {uiText("modelCover.edit")}
            </Button>
            <p id="model-cover-saves-separately" className="text-sm text-muted-foreground">
              {uiText("modelCover.savesSeparately")}
            </p>
          </div>
          <ModelMetadataFields editor={modelMetadataEditor} />
        </>
      )}
    </>
  );
}
