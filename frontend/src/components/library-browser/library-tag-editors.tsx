import { DeferredDialog } from "@/components/deferred-dialog";
import { MultipartModelTagsDialog } from "@/components/multipart-model-tags-dialog";
import { lazyImport } from "@/lib/lazy-component";
import { uiText } from "@/lib/locale";
import type { TagRead } from "@/types";
import type { LibraryResult } from "./use-library-result";
import type { LibraryTagEditors } from "./use-library-tag-editors";

const ModelTagsDialog = lazyImport(() =>
  import("@/components/model-tags-dialog").then((module) => ({ default: module.ModelTagsDialog })),
);

export function LibraryTagDialogs({
  editors: { model, setModel, modelOpen, modelIntent, closeModel, multipart },
  tags,
  result: { listing, authority, refresh },
}: {
  editors: LibraryTagEditors;
  tags: TagRead[];
  result: LibraryResult;
}) {
  return (
    <>
      {multipart && (
        <MultipartModelTagsDialog
          key={`${multipart.item.id}:${multipart.intent}`}
          item={multipart.item}
          availableTags={tags}
          onDataChange={refresh}
          canEdit={
            !authority.authorizationChanged &&
            listing.multipartModels.some(
              (item) =>
                item.id === multipart.item.id &&
                (item.effective_role === "edit" || item.effective_role === "admin"),
            )
          }
          initialOpen
          triggerMode="none"
        />
      )}
      {model && (
        <DeferredDialog open={modelOpen} title={uiText("Model tags")} onClose={closeModel}>
          <ModelTagsDialog
            key={`${model.id}:${modelIntent}`}
            model={model}
            suggestions={tags}
            open={modelOpen}
            onClose={closeModel}
            onSaved={(nextTags, editVersion) => {
              setModel((current) =>
                current ? { ...current, tags: nextTags, ...editVersion } : current,
              );
              void refresh();
            }}
          />
        </DeferredDialog>
      )}
    </>
  );
}
