import { useMemo, useState } from "react";

import type { DocumentRead } from "@/types";
import { changedFields, documentFields, type DocumentFields } from "./draft";
import type { DraftOwner, StoredDraft } from "./draft-storage";
import { useKeptDraft } from "./use-kept-draft";

/** A Document that exists only on this page until its first save creates it. */
export type NewDocument = Omit<DocumentRead, "edit_epoch" | "edit_version"> & {
  edit_epoch: null;
  edit_version: null;
};
export type EditableDocument = DocumentRead | NewDocument;

type Draft = {
  userId: number | null;
  place: string;
  base: EditableDocument;
  fields: DocumentFields;
};

export type DocumentDraft = ReturnType<typeof useDocumentDraft>;

function withStoredBase(doc: EditableDocument, { base }: StoredDraft): EditableDocument {
  const saved = { ...doc, ...documentFields(base) };
  if (saved.edit_epoch === null || base.edit_epoch === null) return saved;
  return { ...saved, edit_epoch: base.edit_epoch, edit_version: base.edit_version };
}

/**
 * The text a person is writing and the saved version it started from. Both are tagged
 * with the account and the Document, so neither survives into another one.
 */
export function useDocumentDraft(userId: number | null, place: string) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const live = draft?.place === place && draft.userId === userId ? draft : null;
  const unsaved = live !== null && changedFields(documentFields(live.base), live.fields).length > 0;
  const owner = useMemo<DraftOwner | null>(
    () => (userId === null ? null : { userId, document: place }),
    [userId, place],
  );
  const content = useMemo(() => {
    if (!live || !unsaved) return null;
    const { edit_epoch, edit_version } = live.base;
    const fields = documentFields(live.base);
    return edit_epoch === null
      ? { base: { ...fields, edit_epoch, edit_version: null }, fields: live.fields }
      : { base: { ...fields, edit_epoch, edit_version }, fields: live.fields };
  }, [live, unsaved]);
  const kept = useKeptDraft(owner, content);

  function start(base: EditableDocument, fields: DocumentFields) {
    setDraft({ userId, place, base, fields });
  }

  return {
    owner,
    editorKey: kept.key,
    refused: kept.refused,
    base: live?.base ?? null,
    fields: live?.fields ?? null,
    unsaved,
    start,
    edit(doc: EditableDocument, change: (fields: DocumentFields) => Partial<DocumentFields>) {
      setDraft((current) => {
        const from =
          current?.place === place && current.userId === userId
            ? current
            : { userId, place, base: doc, fields: documentFields(doc) };
        return { ...from, fields: { ...from.fields, ...change(from.fields) } };
      });
    },
    recover(doc: EditableDocument, stored: StoredDraft) {
      kept.adopt(stored);
      start(withStoredBase(doc, stored), stored.fields);
    },
    clear() {
      kept.forget();
      setDraft(null);
    },
  };
}
