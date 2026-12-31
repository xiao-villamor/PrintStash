import type { DocumentRead, DocumentVisibility } from "@/types";
import type { EditingBase } from "@/types/editing";

/** What a person can change in a Document. */
export interface DocumentFields {
  name: string;
  body: string;
  model_visibility: DocumentVisibility | null;
}
export type DocumentField = keyof DocumentFields;

type DraftVersion = EditingBase | { edit_epoch: null; edit_version: null };
/** The saved content a draft started from. A Document without a row has no version yet. */
export type DraftBase = DocumentFields & DraftVersion;

/**
 * Whether a draft can have started from this Document. One version has one content, so
 * a draft that disagrees with it belonged to another Document that had the same number.
 */
export function startedFrom(
  base: DraftBase,
  document: Pick<DocumentRead, "name" | "body"> & DraftVersion,
): boolean {
  if (base.edit_epoch === null || base.edit_epoch !== document.edit_epoch) return true;
  if (base.edit_version !== document.edit_version) {
    return base.edit_version < document.edit_version;
  }
  return base.name === document.name && base.body === (document.body ?? "");
}

const FIELDS = ["name", "body", "model_visibility"] as const satisfies readonly DocumentField[];

export function documentFields(
  document: Pick<DocumentRead, "name" | "body" | "model_visibility">,
): DocumentFields {
  return {
    name: document.name,
    body: document.body ?? "",
    model_visibility: document.model_visibility,
  };
}

/** The fields that a draft changed. A blank name keeps the saved one. */
export function changedFields(base: DocumentFields, draft: DocumentFields): DocumentField[] {
  return FIELDS.filter((field) =>
    field === "name"
      ? draft.name.trim() !== "" && draft.name.trim() !== base.name
      : draft[field] !== base[field],
  );
}

/** Only what the draft changed, so a save never sends back text that it did not touch. */
export function draftChanges(base: DocumentFields, draft: DocumentFields) {
  const changed = new Set(changedFields(base, draft));
  return {
    ...(changed.has("name") && { name: draft.name.trim() }),
    ...(changed.has("body") && { body: draft.body }),
    ...(changed.has("model_visibility") &&
      draft.model_visibility !== null && { model_visibility: draft.model_visibility }),
  };
}

export interface CombinedDraft {
  fields: DocumentFields;
  conflicts: DocumentField[];
}

/**
 * Carries a draft over a version that somebody else saved. Each field keeps the only
 * change made to it. A field that both sides changed keeps the draft and is a conflict.
 */
export function combineDraft(
  base: DocumentFields,
  draft: DocumentFields,
  latest: DocumentFields,
): CombinedDraft {
  const mine = new Set(changedFields(base, draft));
  if (latest.model_visibility === null) mine.delete("model_visibility");
  const theirs = new Set(changedFields(base, latest));
  const agreed = new Set(changedFields(latest, draft));
  return {
    fields: {
      name: mine.has("name") ? draft.name : latest.name,
      body: mine.has("body") ? draft.body : latest.body,
      model_visibility: mine.has("model_visibility")
        ? draft.model_visibility
        : latest.model_visibility,
    },
    conflicts: FIELDS.filter((field) => mine.has(field) && theirs.has(field) && agreed.has(field)),
  };
}

/**
 * The draft once its reader prefers what is saved. Only the fields in conflict are
 * given up. Without a conflict there is nothing else to choose, so all of it is.
 */
export function yieldDraft(
  base: DocumentFields,
  draft: DocumentFields,
  latest: DocumentFields,
): DocumentFields {
  const { fields, conflicts } = combineDraft(base, draft, latest);
  if (conflicts.length === 0) return latest;
  const given = new Set(conflicts);
  return {
    name: given.has("name") ? latest.name : fields.name,
    body: given.has("body") ? latest.body : fields.body,
    model_visibility: given.has("model_visibility")
      ? latest.model_visibility
      : fields.model_visibility,
  };
}
