import type { ComponentProps } from "react";
import type { ModelCard } from "@/components/model-card";
import type { MultipartModelCard } from "@/components/multipart-model-card";
import { useModelOpenIntent } from "@/features/library/model-detail";
import type { ModelListItem, MultipartModelListItem, TagRead } from "@/types";
import type { LibraryTagEditors } from "./use-library-tag-editors";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySelection } from "./use-library-selection";

export type LibraryModelCards = ReturnType<typeof useLibraryModelCards>;

/**
 * What each Model and set card offers. Callbacks keep their identity across
 * renders, so a selection click or a refresh renders only the cards it changes.
 */
export function useLibraryModelCards(
  { snapshot, href, refresh }: LibraryResult,
  selection: LibrarySelection,
  { open, intent, inspectModel }: LibraryInspection,
  { editModel, editMultipart }: LibraryTagEditors,
  {
    tags,
    showsFolder,
    selectable,
    draggable,
    readsIntent,
  }: {
    tags: TagRead[];
    showsFolder: boolean;
    selectable: boolean;
    draggable: boolean;
    readsIntent: boolean;
  },
) {
  const warmModel = useModelOpenIntent(readsIntent);
  return {
    model: (model: ModelListItem): Omit<ComponentProps<typeof ModelCard>, "arriving"> => ({
      model,
      origin: snapshot?.entry,
      collectionLabel: showsFolder ? model.collection_label : null,
      selectable: selection.active,
      selected: selection.includesModel(model),
      onToggleSelect: selectable ? selection.toggleModel : undefined,
      draggable: draggable && !selection.active,
      onEditTags: editModel,
      onIntent: warmModel,
      onInspect: inspectModel,
      inspected: open && intent?.id === model.id,
    }),
    multipart: (
      item: MultipartModelListItem,
    ): Omit<ComponentProps<typeof MultipartModelCard>, "arriving"> => ({
      item,
      collectionLabel: item.collection_label,
      returnTo: href,
      origin: snapshot?.entry,
      availableTags: tags,
      onDataChange: refresh,
      onEditTags: editMultipart,
      selectable: selection.active,
      selected: selection.multipartRows.has(item.id),
      onToggleSelect: selectable ? selection.toggleMultipart : undefined,
    }),
  };
}
