import { useCallback, useState } from "react";
import { useLibraryStartup } from "@/lib/library-startup-context";
import type { ModelListItem, MultipartModelListItem } from "@/types";

export type LibraryTagEditors = ReturnType<typeof useLibraryTagEditors>;

/** The card whose tags are being edited. Its callbacks stay stable so cards keep their memo. */
export function useLibraryTagEditors() {
  const { request } = useLibraryStartup();
  const [model, setModel] = useState<ModelListItem | null>(null);
  const [modelOpen, setModelOpen] = useState(false);
  const [modelIntent, setModelIntent] = useState(0);
  const [multipart, setMultipart] = useState<{
    item: MultipartModelListItem;
    intent: number;
  } | null>(null);
  const editModel = useCallback((target: ModelListItem) => {
    setModel(target);
    setModelIntent((intent) => intent + 1);
    setModelOpen(true);
  }, []);
  const editMultipart = useCallback(
    (item: MultipartModelListItem) => {
      request("filters");
      setMultipart((previous) => ({ item, intent: (previous?.intent ?? 0) + 1 }));
    },
    [request],
  );
  return {
    editModel,
    editMultipart,
    model,
    setModel,
    modelOpen,
    modelIntent,
    closeModel: () => setModelOpen(false),
    multipart,
  };
}
