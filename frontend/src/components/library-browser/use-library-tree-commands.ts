import { useQueryClient } from "@tanstack/react-query";
import { useModelMoves } from "@/features/library/moves";
import { moveLibraryMultipart } from "@/features/library/multipart";
import { useTaxonomyCommands } from "@/features/library/taxonomy";
import { uiText } from "@/lib/locale";
import type { ModelDrag } from "@/lib/model-dnd";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { OutlinerModelRead } from "@/types";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryResult } from "./use-library-result";

export type LibraryTreeCommands = ReturnType<typeof useLibraryTreeCommands>;

/** Where a dragged Model, set or folder lands, from the gallery or from the tree. */
export function useLibraryTreeCommands(
  { isAuthenticated, showAuthRequiredToast }: LibraryReader,
  { entry, refresh }: LibraryResult,
) {
  const queryClient = useQueryClient();
  const { moveCollection, deleteCollection } = useTaxonomyCommands();
  const modelMoves = useModelMoves(entry, refresh);
  function admitted() {
    if (!isAuthenticated) showAuthRequiredToast();
    return isAuthenticated;
  }
  return {
    modelMoves,
    async moveModel(source: ModelDrag, target: string | null) {
      if (admitted()) await modelMoves.move(source, target);
    },
    async moveMultipart(multipart: OutlinerModelRead, targetId: number | null) {
      if (!admitted()) return;
      const session = getSessionVersion();
      try {
        await moveLibraryMultipart(queryClient, multipart, targetId, session);
        toast.success(uiText("Moved"));
      } catch (error) {
        if (session === getSessionVersion()) toast.error(error);
      }
    },
    async moveCollection(id: number, parentId: number | null) {
      if (!admitted()) return;
      try {
        await moveCollection(id, parentId);
        toast.success(uiText("Moved"));
      } catch (error) {
        toast.error(error);
      }
    },
    async deleteCollection(id: number, recursive: boolean) {
      if (!admitted()) return;
      try {
        await deleteCollection(id, recursive);
        toast.success(uiText("Collection deleted"));
        void refresh();
      } catch (error) {
        toast.error(error);
      }
    },
  };
}
